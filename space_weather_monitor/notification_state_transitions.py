"""Offline composition of C2 evidence with C3 durable state authority.

Only this owner pumps the executor, consumes ingress and admits reconciliation
outcomes. No public method accepts an Outcome or a TransactionResult. Trusted
composition must not independently mutate the supplied ledger, ingress or
journal. This is an application ownership boundary, not a Python sandbox.
"""
from __future__ import annotations

from threading import get_ident

from .notification_async_transport import (
    AsyncNotificationTransport, Exposure, NotificationRequest, Operation, TransactionId,
)
from .notification_independent import independent_origin
from .notification_persistence import (
    ExposureJournal, LoadStatus, Phase, PublicationDisposition as Disposition,
)
from .notification_reconciliation import (
    BoundNotificationDriver, NotificationReconciler, Outcome, OutcomeKind,
)


class NotificationStateTransitions:
    """Single ordinary request at a time; C2 retains its own cleanup authority.

    Queue composition, suppression revalidation and live lifecycle belong to
    later integration. State storage is never performed in authorize().
    """

    def __init__(self, journal, ledger, ingress, binding, connection, driver, *, clock, authorize=None, on_terminal=None):
        if type(journal) is not ExposureJournal or journal.load_status is not LoadStatus.VALID:
            raise ValueError("qualified state required")
        episode = journal.state["channels"]["notification"]["episode"]
        if episode < 0 or binding.session != journal.session:
            raise ValueError("recognized episode and matching session required")
        if ledger.unretired is not None or ledger.reservation is not None:
            raise ValueError("composition requires fresh ownership ledger")
        self._owner = get_ident()
        self._journal = journal
        self._ledger = ledger
        self._recon = NotificationReconciler(ledger, ingress, binding, connection, episode)
        bound = BoundNotificationDriver(driver, ingress, self._recon, binding,
                                        connection, clock=clock)
        self._transport = AsyncNotificationTransport(binding.session, bound, clock=clock)
        self._episode = episode
        self._request = None
        self._pending = None
        self._live = None
        self._slot = None
        self._recovery = None
        self._taken = False
        self._last = (0, -1)
        self._session = binding.session
        self._closing = False
        self._policy = authorize
        self._on_terminal = on_terminal

    def _check(self):
        if get_ident() != self._owner:
            raise RuntimeError("transition owner context required")

    @property
    def slot(self):
        self._check()
        return self._slot

    @property
    def idle(self):
        self._check()
        return (self._request is None and self._transport.recovery_idle
                and self._transport.waiting_count == 0)

    @property
    def retirement_slot(self):
        self._check()
        return self._slot if self._slot is not None and self._ledger.can_close(self._slot) else None

    @property
    def shared_fenced(self):
        self._check()
        return self._recon.shared_identity_fenced or self._recon.independent_unresolved

    @property
    def restart_fenced(self):
        self._check()
        return (self._live is None and self._pending is None
                and self._journal.exposure is not None)

    @property
    def external_uncertainty(self):
        self._check()
        return self.shared_fenced or self._recon.unresolved

    @property
    def recovery_restriction(self):
        self._check()
        if self.restart_fenced:
            return "Restart exposure unresolved; offline recovery required"
        if self.shared_fenced or self._recon.signal_gap:
            return "Notification identity continuity unresolved; restart/recovery required"
        if self._recon.unresolved:
            return "Notification reconciliation unresolved"
        if self._ledger.capacity_exhausted:
            return "Notification identity ledger at capacity; controlled restart required"
        return ""

    def persist_recognition(self, state, *, revision):
        self._check()
        was_active = self._journal.state["channels"]["notification"]["active"]
        result = self._journal.persist_recognition(state, revision=revision)
        channel = self._journal.state["channels"]["notification"]
        episode = channel["episode"]
        if episode > self._episode:
            self._recon.rearm(episode)
            self._episode = episode
        elif was_active and not channel["active"]:
            self._recon.deactivate()
        return result

    def retry_persistence(self):
        self._check()
        return self._journal.retry()

    def _eligible(self, request):
        channel = self._journal.state["channels"]["notification"]
        highest = channel["highest_notified_class"]
        return (channel["active"] and request.episode == channel["episode"]
                and (not channel["acknowledged"] or
                     (highest is not None and request.kp_class > highest)))

    def submit(self, request):
        self._check()
        if type(request) is not NotificationRequest or request.identity.session != self._session:
            return False
        key = request.identity.sequence, request.identity.ordinal
        if key <= self._last or request.admitted_at > self._transport.now:
            return False
        # A rejected ordinary request is terminal, not a retryable envelope.
        self._last = key
        if (self._closing or self._request is not None or self._journal.dirty or self.restart_fenced
                or self._recon.unresolved or self.shared_fenced or self._recon.signal_gap):
            return False
        if request.operation is Operation.PUBLISH and independent_origin(request) is None:
            if request.kp_class is None or not self._eligible(request):
                return False
            if request.notification_id and not self._matches(request):
                return False
            permit = self._journal.prepare(request)
            if permit is None:
                return False
            self._pending = permit
        elif request.operation is Operation.CLOSE:
            if request.cleanup_deadline is not None or not self._matches(request):
                return False
            if not self._ledger.can_close(self._slot):
                return False
        self._request = request
        self._taken = False
        admission = self._transport.submit(request)
        if not admission.accepted:
            self._terminal(admission.result)
        return admission.accepted

    def _matches(self, request):
        slot = self._slot
        return (slot is not None and self._live is not None
                and (request.notification_id, request.expected_owner, request.owner_epoch,
                     request.slot_generation, request.episode) ==
                (slot.notification_id, slot.owner, slot.owner_epoch, slot.generation, slot.episode))

    def _authorize(self, request, owner):
        if self._journal.dirty:
            return "persistence not committed"
        if request.cleanup_deadline is not None:
            return self._recon.authorize(request, owner)
        if request is not self._request:
            return "unregistered request"
        if self._policy is not None and request.operation is Operation.PUBLISH:
            reason = self._policy(request)
            if reason is not None:
                return reason
        if self._pending is not None:
            if not self._eligible(request) or (request.notification_id and
                    (not self._matches(request) or not self._ledger.can_replace(self._slot, request.episode))):
                return "persistent publication no longer eligible"
            if not self._journal.take(self._pending, request):
                return "persistent permit not eligible"
            self._taken = True
        return self._recon.authorize(request, owner)

    def pump(self):
        self._check()
        batch = self._transport.advance(self._authorize)
        outcomes = []
        for result in batch.results:
            out = self._terminal(result)
            if out is not None:
                outcomes.append(out)
        if batch.retired is not None:
            out = self._recon.late(batch.retired)
            if out is not None:
                outcomes.append(out)
        deferred = self._recon.take_deferred_kp_outcome()
        if deferred is not None:
            self._closure_outcome(deferred)
            outcomes.append(deferred)
        self._contain_lost_slot()
        return tuple(outcomes)

    def signal(self, evidence):
        self._check()
        out = self._recon.closure(evidence)
        if type(out) is Outcome:
            self._closure_outcome(out)
        self._contain_lost_slot()
        return out

    def control(self, evidence):
        self._check()
        accepted = self._recon.control(evidence)
        if accepted:
            self._contain_lost_slot()
        return accepted

    def _contain_lost_slot(self):
        # Shared fences may restrict availability without a Kp delivery failure.
        if self._slot is None or self._live is None or self._ledger.can_close(self._slot):
            return
        if self._pending is not None:
            if not self._taken and self._journal.previous_exposure is not None and (
                    self._journal.previous_exposure.phase is Phase.LIVE):
                self._journal.settle_previous(self._live, retired=False)
        elif self._journal.exposure.phase is Phase.LIVE:
            self._journal.mark_unresolved(self._live)

    def _closure_outcome(self, out):
        if out.identity is not None or out.slot is None or out.slot != self._slot or self._live is None:
            return
        if out.kind is OutcomeKind.CLOSED:
            # A qualified closure during a pending pre-send replacement revokes
            # the old slot before its eventual no-send disposition.
            if self._pending is not None:
                if self._taken:
                    return
                self._journal.settle_previous(self._live, retired=True,
                                              acknowledge=out.dismissal_candidate)
            else:
                self._journal.retire(self._live, acknowledge=out.dismissal_candidate)
            self._slot = self._live = None
        elif out.kind is OutcomeKind.UNCERTAIN:
            # Deferred independent-origin loss is not a Kp delivery failure.
            uncertainty = out.reason == "unknown close reason"
            if self._pending is not None:
                if not self._taken:
                    self._journal.settle_previous(self._live, retired=False,
                                                  uncertain=uncertainty)
            else:
                self._journal.mark_unresolved(self._live, uncertain=uncertainty)

    def _terminal(self, result):
        out = self._recon.terminal(result)
        request = self._request
        if request is None or result.identity != request.identity:
            return out  # cleanup terminal is evidence, not release
        permit = self._pending
        if permit is not None:
            if (type(out) is Outcome and out.kind is OutcomeKind.NOT_SENT) or (
                    out is None and result.exposure is Exposure.NOT_SENT):
                self._journal.finish(permit, Disposition.NOT_SENT)
            elif (type(out) is Outcome and out.kind in (OutcomeKind.ADOPTED, OutcomeKind.REPLACED)
                  and out.slot is not None and out.slot.episode == request.episode):
                self._journal.finish(permit, Disposition.LIVE, qualified=True)
                self._live, self._slot = permit, out.slot
            elif (type(out) is Outcome and out.kind is OutcomeKind.CLOSED
                  and out.slot is None and out.episode == request.episode):
                self._journal.finish(permit, Disposition.RETIRED, qualified=True,
                                     acknowledge=out.dismissal_candidate)
                self._live = self._slot = None
            else:
                self._journal.finish(permit, Disposition.UNRESOLVED, qualified=True)
                self._live = permit
                self._recovery = request.identity
            self._pending = None
        elif request.operation is Operation.CLOSE and self._live is not None:
            if type(out) is Outcome and out.kind is OutcomeKind.CLOSED and out.slot == self._slot:
                self._journal.retire(self._live)
                self._slot = self._live = None
            elif type(out) is Outcome and out.kind is OutcomeKind.UNCERTAIN:
                self._journal.mark_unresolved(self._live, uncertain=True)
                self._recovery = request.identity
        # Independent outcomes never call a Kp result transition. Any
        # actual loss of slot continuity is handled separately by ledger.
        self._request = None
        self._taken = False
        # Report every ordinary wire terminal, even when no reconciliation
        # context was created (e.g. absent owner before mutation).
        if self._on_terminal is not None:
            self._on_terminal(result, out)
        return out

    @property
    def shutdown_complete(self):
        self._check()
        return self._transport.shutdown_complete

    @property
    def shutdown_overrun(self):
        self._check()
        return self._transport.shutdown_overrun

    def begin_shutdown(self, *, deadline=None):
        """Stop admission, admit cancellation results, and keep pumping drain."""
        self._check()
        self._closing = True
        return tuple(out for result in self._transport.begin_shutdown(deadline=deadline)
                     if (out := self._terminal(result)) is not None)

    def lose_binding(self):
        """Invalidate evidence, never assert external popup retirement."""
        self._check()
        self._recon.lose_binding()
        self._contain_lost_slot()

    def begin_cleanup(self):
        self._check()
        if self._closing or self._journal.dirty or self._recovery is None or self._request is not None:
            return None
        return self._recon.begin_cleanup(self._transport)

    def queue_cleanup(self, identity):
        self._check()
        if (self._closing or self._journal.dirty or self._recovery is None or type(identity) is not TransactionId
                or identity.session != self._session or self._request is not None):
            return None
        key = identity.sequence, identity.ordinal
        if key <= self._last:
            return None
        self._last = key
        return self._recon.queue_cleanup(self._transport, identity)

    def resolve_cleanup(self):
        self._check()
        if self._recovery is None or self._live is None:
            return None
        out = self._recon.resolve_cleanup(self._transport)
        if (type(out) is Outcome and out.kind is OutcomeKind.RECOVERED
                and out.identity == self._recovery and out.episode == self._live.request.episode):
            self._journal.retire(self._live, recovered=True)
            self._live = self._slot = self._recovery = None
        return out
