"""KPA-04C2B offline reconciliation. No live bus or persistence authority.

The bound driver is a composition seam for a previously qualified connection.
Live acquisition, AddMatch/RemoveMatch and external cleanup remain later work.
All callbacks, owner observations and pump results must be consumed on the
same context, in local ingress order, before starting another wire operation.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from threading import get_ident
from time import monotonic

from .notification_async_transport import (
    AsyncNotificationTransport, BoundMutation, Exposure, NotificationRequest, Operation, ReplyKind,
    RetiredReply, Stage, Status, TransactionId, TransactionResult, TRANSACTION_SECONDS, WireReply,
)
from .notification_ownership import (
    BusBinding, IndependentStatus, NotificationOwnership, OwnerEvidence, OwnerStatus,
    OwnershipError, ReservationResolution, SlotIdentity, SlotReservation,
)
from .notification_signal_ingress import (
    CloseEvidence, IngressFault, NotificationSignalIngress, OwnerChange,
)

from .notification_cleanup import CleanupAuthority, CleanupGroup, CleanupTarget
from .notification_independent import (
    IndependentKind, IndependentOutcome, IndependentPublication, independent_origin,
)

EARLY_CLOSE_CAPACITY = 32
UINT32_MAX = (1 << 32) - 1


class ReconciliationError(RuntimeError):
    pass


class OutcomeKind(str, Enum):
    ADOPTED = "adopted"
    REPLACED = "replaced"
    CLOSED = "closed"
    NOT_SENT = "not_sent"
    UNCERTAIN = "uncertain"
    CLEANUP_ONLY = "cleanup_only"
    RECOVERED = "recovered"


@dataclass(frozen=True, slots=True)
class Outcome:
    identity: TransactionId | None  # None for idle closure.
    kind: OutcomeKind
    slot: SlotIdentity | None = None
    notification_id: int | None = None
    dismissal_candidate: bool = False
    reason: str = ""
    episode: int | None = None
    closure_evidence: CloseEvidence | None = None

    def __post_init__(self):
        if self.identity is not None and type(self.identity) is not TransactionId:
            raise ValueError("invalid outcome identity")
        if type(self.kind) is not OutcomeKind:
            raise ValueError("invalid outcome kind")
        if self.slot is not None and type(self.slot) is not SlotIdentity:
            raise ValueError("invalid outcome slot")
        if self.notification_id is not None and (
            type(self.notification_id) is not int or not 1 <= self.notification_id <= UINT32_MAX
        ):
            raise ValueError("invalid outcome ID")
        if self.episode is not None and (
            type(self.episode) is not int or self.episode <= 0
        ):
            raise ValueError("invalid outcome episode")
        if self.closure_evidence is not None and (
            type(self.closure_evidence) is not CloseEvidence
            or self.closure_evidence.notification_id != self.notification_id
        ):
            raise ValueError("invalid outcome closure evidence")
        if type(self.dismissal_candidate) is not bool or (
            self.dismissal_candidate and (
                self.kind is not OutcomeKind.CLOSED or self.episode is None
                or self.closure_evidence is None or self.closure_evidence.reason != 2
            )
        ):
            raise ValueError("invalid dismissal candidate")
        if type(self.reason) is not str or len(self.reason) > 256:
            raise ValueError("invalid outcome reason")


@dataclass(frozen=True, slots=True)
class UnresolvedEvidence:
    """Bounded handoff to C2C; not permission to send cleanup or acknowledge."""
    request: NotificationRequest
    binding: BusBinding
    owner: str
    epoch: int
    authority_generation: int
    slot: SlotIdentity | None
    reservation: SlotReservation | None
    mutation: BoundMutation | None
    returned_id: int | None
    early: tuple[CloseEvidence, ...]
    overflow: bool
    signal_gap: bool
    diagnostic: str
    terminal_result: TransactionResult

    def __post_init__(self):
        if (type(self.request) is not NotificationRequest
                or type(self.binding) is not BusBinding
                or self.request.identity.session != self.binding.session
                or type(self.early) is not tuple or len(self.early) > EARLY_CLOSE_CAPACITY
                or any(type(event) is not CloseEvidence for event in self.early)
                or type(self.overflow) is not bool or type(self.signal_gap) is not bool
                or type(self.owner) is not str or not self.owner.startswith(":")
                or type(self.epoch) is not int or self.epoch <= 0
                or type(self.authority_generation) is not int or self.authority_generation <= 0
                or type(self.terminal_result) is not TransactionResult
                or self.terminal_result.identity != self.request.identity):
            raise ValueError("invalid unresolved evidence")
        if self.slot is not None and type(self.slot) is not SlotIdentity:
            raise ValueError("invalid unresolved slot")
        if self.reservation is not None and type(self.reservation) is not SlotReservation:
            raise ValueError("invalid unresolved reservation")
        if self.mutation is not None and type(self.mutation) is not BoundMutation:
            raise ValueError("invalid unresolved mutation")
        if self.returned_id is not None and (
            type(self.returned_id) is not int or not 1 <= self.returned_id <= UINT32_MAX
        ):
            raise ValueError("invalid unresolved ID")
        if type(self.diagnostic) is not str or len(self.diagnostic) > 256:
            raise ValueError("invalid unresolved diagnostic")


@dataclass(slots=True)
class _Context:
    request: NotificationRequest
    binding: BusBinding
    owner: str
    epoch: int
    authority_generation: int
    reservation: SlotReservation | None
    slot: SlotIdentity | None
    mutation: BoundMutation | None = None
    invalidated: bool = False
    overflow: bool = False
    terminal: bool = False
    returned_id: int | None = None
    late_reported: bool = False
    diagnostic: str = ""
    terminal_result: TransactionResult | None = None
    cleanup_safe: bool = True
    cleanup_generation: int = 0


class NotificationReconciler:
    """Single unresolved Kp mutation; authoritative adoption is local only.

    A caller must use authorize through AsyncNotificationTransport.advance,
    then deliver the bound driver's submission/callback evidence, followed
    by transport terminal results. No acknowledgement is persisted here.
    An unresolved terminal is deliberately retained; C2C must qualify
    cleanup before releasing it. No automatic retry or release on timeout.
    """

    def __init__(self, ledger: NotificationOwnership, ingress: NotificationSignalIngress,
                 binding: BusBinding, connection, episode: int):
        if type(ledger) is not NotificationOwnership or type(ingress) is not NotificationSignalIngress:
            raise ValueError("invalid reconciliation foundations")
        if type(binding) is not BusBinding or type(episode) is not int or episode < 0:
            raise ValueError("invalid reconciliation binding or episode")
        if ledger.snapshot.binding != binding:
            raise ReconciliationError("ownership binding mismatch")
        self._ledger = ledger
        self._ingress = ingress
        self._binding = binding
        self._connection = connection
        self._episode = episode
        self._thread = get_ident()
        self._context: _Context | None = None
        self._early: dict[int, CloseEvidence] = {}
        self._last_signal = ingress.sequence
        self._signal_count = ingress.signal_count
        self._signal_gap = False
        self._last_transaction = (0, -1)
        self._adopted_at = 0
        self._cleanup = None
        self._cleanup_transport = None
        self._cleanup_started = False
        self._executor = None
        self._independent = None
        self._identity_collision = False
        self._independent_fence = False
        self._deferred_kp = None

    def _check(self):
        if get_ident() != self._thread:
            raise RuntimeError("reconciliation owner context required")

    @property
    def unresolved(self):
        self._check()
        return self._context is not None and self._context.terminal

    @property
    def early_count(self):
        self._check()
        return len(self._early)

    @property
    def active_identity(self):
        self._check()
        return (self._context.request.identity if self._context else
                self._independent.request.identity if self._independent else None)

    @property
    def cleanup_id(self):
        self._check()
        return self._context.returned_id if self.unresolved else None

    @property
    def signal_gap(self):
        self._check()
        return self._signal_gap

    @property
    def unresolved_evidence(self):
        self._check()
        ctx = self._context
        if ctx is None or not ctx.terminal:
            return None
        return UnresolvedEvidence(
            ctx.request, ctx.binding, ctx.owner, ctx.epoch, ctx.authority_generation,
            ctx.slot, ctx.reservation, ctx.mutation, ctx.returned_id,
            tuple(self._early.values()), ctx.overflow, self._signal_gap, ctx.diagnostic,
            ctx.terminal_result,
        )

    def _fence_signal_gap(self):
        self._signal_gap = True
        if self._deferred_kp is not None:
            self._deferred_kp = replace(self._deferred_kp, dismissal_candidate=False)
        if self._independent is not None:
            self._independent.invalidated = True
        if self._cleanup is not None:
            self._cleanup.invalidate()
        if self._context is not None:
            self._context.cleanup_safe = False
            self._invalidate(self._context)
        slot = self._ledger.unretired
        if slot is not None:
            self._ledger.detach(slot)

    def _signal_continuous(self):
        if self._ingress.signal_count != self._signal_count:
            self._fence_signal_gap()
        return not self._signal_gap

    def _invalidate(self, context):
        context.invalidated = True
        if context.reservation is not None:
            self._ledger.invalidate_reservation(context.reservation)

    def _clear(self):
        self._context = None
        self._cleanup = None
        self._cleanup_transport = None
        self._cleanup_started = False
        self._early.clear()
        # Keep a bounded historical sender only for the known unretired slot.
        slot = self._ledger.unretired
        self._ingress.watch_historical_sender(
            self._binding, self._connection, slot.owner if slot else None)

    def authorize(self, request, owner):
        """Nonreentrant policy query immediately before MUTATE.

        Kp and independent requests share execution, never lifecycle authority.
        """
        self._check()
        if not self._signal_continuous():
            return "signal delivery continuity unresolved"
        if self.shared_identity_fenced:
            return "shared identity evidence unresolved"
        if self._independent is not None:
            return "independent transaction or identity unresolved"
        if self._deferred_kp is not None:
            return "deferred Kp outcome not consumed"
        if type(request) is NotificationRequest and request.cleanup_deadline is not None:
            if (self._cleanup is not None and self._cleanup_current()
                    and self._cleanup.authorizes(request, owner, self._cleanup_transport.now)):
                return None
            return "cleanup authority not qualified"
        if self._context is not None:
            return "previous mutation or exposure unresolved"
        if type(request) is not NotificationRequest or request.identity.session != self._binding.session:
            return "foreign request"
        key = (request.identity.sequence, request.identity.ordinal)
        if key <= self._last_transaction:
            return "stale transaction identity"
        snap = self._ledger.snapshot
        if (not self._ingress.mutation_ready or snap.binding != self._binding
                or snap.status is not OwnerStatus.KNOWN or snap.owner != owner):
            return "owner or subscription not qualified"
        if independent_origin(request) is not None:
            if self._ledger.reservation is not None or (
                self._ledger.unretired is not None
                and not self._ledger.can_close(self._ledger.unretired)
            ):
                return "shared exposure unresolved"
            try:
                self._independent = IndependentPublication(request, self._ledger, self._binding, owner)
            except OwnershipError as exc:
                return str(exc)
            self._last_transaction = key
            return None
        if request.operation is Operation.PUBLISH and (
            request.origin != "production" or request.official_key or request.kp_class is None
            or request.kind not in ("kp_notification", "kp_combined")
        ):
            return "publication origin or kind not qualified"
        if request.operation is Operation.CLOSE and (
            request.kind not in ("kp_notification", "kp_combined", "kp_retirement")
            or request.official_key
        ):
            return "non-Kp close has no slot authority"
        if request.episode is None or request.episode <= 0 or request.episode != self._episode:
            # Close of a retiring previous episode is allowed below.
            if request.operation is not Operation.CLOSE:
                return "episode no longer current"
        reservation = None
        slot = None
        if request.notification_id:
            slot = self._ledger.unretired
            if (slot is None or request.notification_id != slot.notification_id
                    or request.expected_owner != slot.owner
                    or request.owner_epoch != slot.owner_epoch
                    or request.slot_generation != slot.generation
                    or request.episode != slot.episode):
                return "existing slot identity mismatch"
            if request.operation is Operation.CLOSE:
                if not self._ledger.can_close(slot):
                    return "close not qualified"
            elif not self._ledger.can_replace(slot, self._episode):
                return "replacement not qualified"
        else:
            if request.operation is not Operation.PUBLISH or request.origin != "production":
                return "publication origin not qualified"
            if request.expected_owner is not None and request.expected_owner != owner:
                return "expected owner mismatch"
            if request.owner_epoch is not None and request.owner_epoch != snap.epoch:
                return "expected epoch mismatch"
            try:
                reservation = self._ledger.reserve_new(self._episode)
            except OwnershipError as exc:
                return str(exc)
        self._last_transaction = key
        self._context = _Context(request, self._binding, owner, snap.epoch,
                                 snap.authority_generation, reservation, slot)
        self._context.cleanup_generation = snap.authority_generation
        self._early.clear()
        self._ingress.watch_historical_sender(self._binding, self._connection, owner)
        return None

    def submitted(self, request, owner):
        """Record mutation handoff before the underlying driver is called."""
        self._check()
        independent = self._independent
        if independent is not None and independent.request == request:
            if (owner != independent.owner or not independent.current(self._ledger)
                    or not self._signal_continuous() or not self._ingress.mutation_ready):
                independent.invalidated = True
                raise ReconciliationError("independent mutation binding lost")
            stamp = self._ingress.wire_stamp(self._binding, self._connection)
            try:
                return independent.submit(stamp)
            except OwnershipError as exc:
                raise ReconciliationError("independent submission rejected") from exc
        if request.cleanup_deadline is not None:
            if not self._cleanup_current() or owner != self._cleanup.authority.owner:
                raise ReconciliationError("cleanup binding lost")
            stamp = self._ingress.wire_stamp(self._binding, self._connection)
            if stamp is None:
                raise ReconciliationError("cleanup stamp unavailable")
            try:
                return self._cleanup.submitted(request, stamp, self._cleanup_transport.now)
            except RuntimeError as exc:
                raise ReconciliationError("cleanup submission rejected") from exc
        ctx = self._context
        if (ctx is None or ctx.request != request or ctx.owner != owner
                or ctx.mutation is not None or ctx.invalidated or ctx.terminal):
            raise ReconciliationError("mutation has no current authorization")
        stamp = self._ingress.wire_stamp(ctx.binding, self._connection)
        if stamp is None or not self._current(ctx):
            self._invalidate(ctx)
            raise ReconciliationError("mutation binding lost")
        ctx.mutation = BoundMutation(request.identity, owner, stamp)
        return ctx.mutation

    def wire_reply(self, submission, reply):
        """Capture the first callback for this exact mutation; no adoption."""
        self._check()
        independent = self._independent
        if (independent is not None and type(submission) is BoundMutation
                and independent.request.identity == submission.identity):
            stamp = self._ingress.wire_stamp(self._binding, self._connection)
            if stamp is None:
                independent.invalidated = True
                return False
            return independent.reply(submission, stamp, reply)
        if (self._cleanup is not None and self._cleanup.pending is not None
                and type(submission) is BoundMutation
                and submission.identity == self._cleanup.pending.identity):
            stamp = self._ingress.wire_stamp(self._binding, self._connection)
            if stamp is None:
                self._cleanup.invalidate()
                return False
            return self._cleanup.reply(submission, stamp, reply)
        ctx = self._context
        if (ctx is None or type(submission) is not BoundMutation
                or ctx.mutation != submission or submission.received is not None
                or type(reply) is not WireReply):
            return False
        stamp = self._ingress.wire_stamp(ctx.binding, self._connection)
        if stamp is None:
            self._invalidate(ctx)
            # Do not relabel evidence with a fresh connection. A stale raw
            # reply may be reported as cleanup-only via the terminal seam.
            return False
        ctx.mutation = replace(submission, received=stamp, reply=reply)
        if (ctx.request.operation is Operation.PUBLISH and reply.kind is ReplyKind.OK
                and type(reply.value) is int and 1 <= reply.value <= UINT32_MAX):
            ctx.returned_id = reply.value
        return True

    def _current(self, ctx):
        snap = self._ledger.snapshot
        return (self._signal_continuous() and not ctx.invalidated and not ctx.overflow
                and self._ingress.mutation_ready and snap.binding == ctx.binding
                and snap.owner == ctx.owner and snap.epoch == ctx.epoch
                and snap.authority_generation == ctx.authority_generation
                and (ctx.request.operation is Operation.CLOSE or ctx.request.episode == self._episode))

    def rearm(self, episode: int):
        self._check()
        if type(episode) is not int or episode <= self._episode:
            raise ValueError("episode must advance")
        self._episode = episode
        self.deactivate()

    def deactivate(self):
        """Revoke Kp publication/ACK authority at the inactive transition."""
        self._check()
        independent = self._independent
        independent_current = (independent is not None and independent.current(self._ledger)
                               and self._signal_continuous())
        ctx = self._context
        if ctx is not None:
            self._check_cleanup_continuity(ctx)
            self._invalidate(ctx)
        slot = self._ledger.active
        if slot is not None:
            self._ledger.begin_retirement(slot)
        if ctx is not None:
            ctx.cleanup_generation = self._ledger.snapshot.authority_generation
        if independent_current:
            independent.generation = self._ledger.snapshot.authority_generation
        # A previously qualified dismissal cannot acquire new-episode authority.
        if self._deferred_kp is not None:
            self._deferred_kp = replace(self._deferred_kp, dismissal_candidate=False)

    def lose_binding(self):
        """A retired/closed connection cannot provide further continuity."""
        self._check()
        self._fence_signal_gap()

    def _accept_signal(self, event):
        if (event.binding != self._binding or event.sequence <= self._last_signal
                or event is not self._ingress.latest_signal):
            return False
        count = self._ingress.signal_count
        if count != self._signal_count + 1:
            self._fence_signal_gap()
        self._signal_count = count
        self._last_signal = event.sequence
        return True

    def control(self, event):
        """Owner changes/faults are delivered immediately, not ordinary queue work."""
        self._check()
        if type(event) not in (OwnerChange, IngressFault):
            raise ValueError("invalid control event")
        if not self._accept_signal(event):
            return False
        if self._context is not None:
            self._context.cleanup_safe = False
            self._invalidate(self._context)
        if self._cleanup is not None:
            self._cleanup.invalidate()
        if self._independent is not None:
            self._independent.invalidated = True
        if self._deferred_kp is not None:
            self._deferred_kp = replace(self._deferred_kp, dismissal_candidate=False)
        return True

    def closure(self, evidence: CloseEvidence):
        self._check()
        if type(evidence) is not CloseEvidence:
            raise ValueError("invalid close evidence")
        if not self._accept_signal(evidence):
            return None
        if self.shared_identity_fenced:
            return None
        existing = self._ledger.independent_entry(
            evidence.binding.guid, evidence.sender, evidence.notification_id)
        if existing is not None:
            return self._independent_close(existing, evidence)
        if self._independent is not None:
            if self._independent.mutation is not None:
                self._independent.closure(evidence)
                return None
            # No mutation handed off yet: ordinary Kp closure is not ambiguous.
            current = self._independent.current(self._ledger)
            result = self._idle_closure(evidence)
            if current:
                self._independent.generation = self._ledger.snapshot.authority_generation
            return result
        ctx = self._context
        if self._cleanup is not None:
            if not self._cleanup_current(require_ready=False):
                self._cleanup.invalidate()
            self._cleanup.observe(evidence, self._cleanup_transport.now)
        if ctx is not None and ctx.mutation is not None:
            if (evidence.sender != ctx.owner or evidence.binding != ctx.binding
                    or evidence.sequence <= ctx.mutation.submitted.sequence):
                return None
            if evidence.notification_id in self._early:
                old = self._early[evidence.notification_id]
                if old.reason != evidence.reason:
                    ctx.cleanup_safe = False
                    if self._cleanup is not None:
                        self._cleanup.invalidate()
                    self._invalidate(ctx)
                return None
            if len(self._early) >= EARLY_CLOSE_CAPACITY:
                ctx.overflow = True
                ctx.cleanup_safe = False
                if self._cleanup is not None:
                    self._cleanup.invalidate()
                self._invalidate(ctx)
                return None
            self._early[evidence.notification_id] = evidence
            if ctx.terminal and (
                evidence.notification_id == ctx.returned_id
                or (ctx.slot is not None and evidence.notification_id == ctx.slot.notification_id)
            ):
                # C2C owns qualified late cleanup. Keep context fenced.
                return Outcome(ctx.request.identity, OutcomeKind.CLEANUP_ONLY,
                               ctx.slot, evidence.notification_id, reason="late close evidence")
            return None
        return self._idle_closure(evidence)

    def _idle_closure(self, evidence):
        ctx = self._context
        slot = self._ledger.unretired
        snap = self._ledger.snapshot
        if (slot is None or evidence.notification_id != slot.notification_id
                or evidence.sender != slot.owner or evidence.binding.guid != slot.bus_guid
                or evidence.binding.client != slot.client):
            return None
        # An idle close is authoritative only for an active/retiring slot
        # and current owner epoch. Old-daemon evidence is cleanup only.
        if (self._signal_gap or not evidence.current_owner or not evidence.subscriptions_ready
                or snap.binding != evidence.binding or snap.epoch != evidence.owner_epoch
                or snap.authority_generation != evidence.authority_generation
                or slot.owner_epoch != snap.epoch
                or evidence.sequence <= self._adopted_at
                or not self._ledger.can_close(slot)):
            return Outcome(None, OutcomeKind.CLEANUP_ONLY, slot, slot.notification_id,
                           reason="closure lacks current ownership")
        if evidence.reason not in (1, 2, 3):
            self._ledger.detach(slot)
            return Outcome(None, OutcomeKind.UNCERTAIN, slot, slot.notification_id,
                           reason="unknown close reason")
        active = self._ledger.active == slot and slot.episode == self._episode
        self._ledger.record_confirmed_retirement(slot)
        if ctx is not None:
            self._invalidate(ctx)
        return Outcome(None, OutcomeKind.CLOSED, slot, slot.notification_id,
                       active and evidence.reason == 2, episode=slot.episode,
                       closure_evidence=evidence)

    def _uncertain(self, ctx, reason):
        self._signal_continuous()
        self._check_cleanup_continuity(ctx)
        self._invalidate(ctx)
        ctx.terminal = True
        ctx.diagnostic = reason
        if ctx.slot is not None:
            self._ledger.detach(ctx.slot)
        ctx.cleanup_generation = self._ledger.snapshot.authority_generation
        return Outcome(ctx.request.identity, OutcomeKind.UNCERTAIN, ctx.slot,
                       ctx.returned_id or (ctx.slot.notification_id if ctx.slot else None),
                       reason=reason)

    def terminal(self, result: TransactionResult):
        """Admit exactly one terminal for the authorized transaction."""
        self._check()
        if type(result) is not TransactionResult:
            raise ValueError("invalid terminal result")
        independent = self._independent
        if independent is not None and result.identity == independent.request.identity:
            if independent.terminal:
                return None
            current = self._signal_continuous() and self._ingress.mutation_ready
            try:
                outcome = independent.finish(result, self._ledger, current)
            except OwnershipError:
                independent.unsafe = True
                outcome = independent.outcome(IndependentKind.UNCERTAIN,
                                              detail="independent identity retention failed")
            return self._finish_independent(independent, outcome)
        if self._cleanup is not None and self._cleanup.terminal(result):
            return Outcome(result.identity, OutcomeKind.CLEANUP_ONLY,
                           notification_id=result.requested_id, reason="cleanup terminal; closure proof required")
        ctx = self._context
        if ctx is None or ctx.terminal or result.identity != ctx.request.identity:
            return None
        req = ctx.request
        ctx.terminal_result = result
        if (result.operation != req.operation or result.requested_id != req.notification_id
                or result.owner_epoch != req.owner_epoch
                or result.slot_generation != req.slot_generation
                or result.admitted_at != req.admitted_at):
            ctx.cleanup_safe = False
            return self._uncertain(ctx, "terminal request identity mismatch")
        if result.exposure is Exposure.NOT_SENT:
            if ctx.mutation is not None:
                ctx.cleanup_safe = False
                return self._uncertain(ctx, "no-send contradicts mutation handoff")
            if ctx.reservation is not None:
                self._ledger.resolve_reservation(ctx.reservation, ReservationResolution.NOT_SENT)
            self._clear()
            return Outcome(req.identity, OutcomeKind.NOT_SENT)
        if ctx.returned_id is not None:
            independent_entry = self._ledger.independent_entry(ctx.binding.guid, ctx.owner, ctx.returned_id)
            if independent_entry is not None:
                self._ledger.mark_independent_uncertain(independent_entry)
                self._identity_collision = True
                ctx.cleanup_safe = False
                return self._uncertain(ctx, "Kp result collided with independent identity")
        if result.returned_id is not None and ctx.returned_id != result.returned_id:
            ctx.cleanup_safe = False
            return self._uncertain(ctx, "unbound or conflicting returned identity")
        m = ctx.mutation
        if (result.status is not Status.COMPLETED or m is None or m.received is None
                or m.reply.kind is not ReplyKind.OK or not self._current(ctx)
                or result.owner_before != ctx.owner or result.owner_after != ctx.owner):
            return self._uncertain(ctx, "unqualified completion or exposure")
        expected_value = result.returned_id if req.operation is Operation.PUBLISH else None
        if m.reply.value != expected_value:
            ctx.cleanup_safe = False
            return self._uncertain(ctx, "wire callback contradicts terminal result")
        ident = result.returned_id if req.operation is Operation.PUBLISH else req.notification_id
        early = self._early.get(ident)
        if early is not None and (
            not early.current_owner or not early.subscriptions_ready
            or early.owner_epoch != ctx.epoch
            or early.authority_generation != ctx.authority_generation
            or early.reason not in (1, 2, 3)
        ):
            return self._uncertain(ctx, "unqualified early closure")
        if req.operation is Operation.CLOSE:
            # A method reply is not proof of popup disappearance. Even a
            # matching signal must precede release in this checkpoint.
            if early is None:
                return self._uncertain(ctx, "close reply without closure evidence")
            self._ledger.record_confirmed_retirement(ctx.slot)
            self._clear()
            return Outcome(req.identity, OutcomeKind.CLOSED, ctx.slot, ident,
                           episode=ctx.slot.episode, closure_evidence=early)
        if ctx.slot is not None:
            if early is not None:
                return self._uncertain(ctx, "closure during replacement")
            try:
                slot = self._ledger.qualify_replacement(ctx.slot, self._episode, ident)
            except (OwnershipError, ValueError):
                return self._uncertain(ctx, "replacement identity not qualified")
            self._clear()
            return Outcome(req.identity, OutcomeKind.REPLACED, slot, ident)
        if self._ledger.has_wire_history(ctx.binding.guid, ctx.owner, ident):
            return self._uncertain(ctx, "recycled notification identity")
        if early is not None:
            self._ledger.resolve_reservation(
                ctx.reservation, ReservationResolution.EXPOSURE_RETIRED, ident)
            self._clear()
            return Outcome(req.identity, OutcomeKind.CLOSED, notification_id=ident,
                           dismissal_candidate=early.reason == 2, episode=req.episode,
                           closure_evidence=early)
        try:
            slot = self._ledger.adopt_new(ctx.reservation, ident)
        except (OwnershipError, ValueError):
            return self._uncertain(ctx, "slot adoption rejected")
        self._adopted_at = m.submitted.sequence
        self._clear()
        return Outcome(req.identity, OutcomeKind.ADOPTED, slot, ident)

    def _check_cleanup_continuity(self, ctx):
        snap = self._ledger.snapshot
        if (snap.binding != ctx.binding or snap.owner != ctx.owner or snap.epoch != ctx.epoch
                or snap.authority_generation != ctx.cleanup_generation):
            ctx.cleanup_safe = False
        return ctx.cleanup_safe

    def _cleanup_current(self, *, require_ready=True):
        ctx, group = self._context, self._cleanup
        return (not self.shared_identity_fenced and self._independent is None
                and ctx is not None and group is not None and self._signal_continuous()
                and self._check_cleanup_continuity(ctx) and not ctx.overflow
                and (not require_ready or self._ingress.mutation_ready)
                and self._ingress.subscriptions_ready
                and self._ledger.snapshot.authority_generation == group.authority.generation
                and self._cleanup_transport.now < group.authority.deadline)

    @property
    def cleanup_authority(self):
        self._check()
        return self._cleanup.authority if self._cleanup else None

    @property
    def cleanup_retired_ids(self):
        self._check()
        return self._cleanup.retired_ids if self._cleanup else ()

    def bind_executor(self, transport):
        self._check()
        if type(transport) is not AsyncNotificationTransport or self._executor is not None:
            raise ReconciliationError("executor binding must be exclusive")
        self._executor = transport

    def begin_cleanup(self, transport):
        """Mint a single recovery group only after the original physical drain.

        Same binding/epoch continuity is required. A historical owner signal
        alone does not qualify a detached ID for active close.
        """
        self._check()
        ctx = self._context
        if (self.shared_identity_fenced or self._independent is not None
                or transport is not self._executor or type(transport) is not AsyncNotificationTransport
                or not transport.recovery_idle
                or ctx is None or not ctx.terminal or self._cleanup_started
                or not self._signal_continuous() or not self._check_cleanup_continuity(ctx)
                or ctx.overflow or not self._ingress.mutation_ready):
            return None
        m = ctx.mutation
        if m is None:
            return None
        req = ctx.request
        if req.operation is Operation.PUBLISH:
            if (m.received is None or m.reply.kind is not ReplyKind.OK
                    or ctx.returned_id is None or m.reply.value != ctx.returned_id):
                return None
        elif (ctx.slot is None or m.received is None
              or m.reply.kind is not ReplyKind.OK or m.reply.value is not None):
            # A cancelled/failed original close may still execute remotely.
            # No passive release until a bound successful reply exists.
            return None
        if ctx.slot is not None and self._ledger.unretired != ctx.slot:
            return None
        if ctx.reservation is not None and self._ledger.reservation != ctx.reservation:
            return None
        targets = []
        if ctx.slot is not None:
            minimum = (m.received.sequence if req.operation is Operation.PUBLISH
                       else m.submitted.sequence)
            targets.append(CleanupTarget(ctx.slot.notification_id, ctx.slot.generation, True, minimum))
        if req.operation is Operation.PUBLISH and (
            ctx.slot is None or ctx.returned_id != ctx.slot.notification_id
        ):
            if (self._ledger.has_wire_history(ctx.binding.guid, ctx.owner, ctx.returned_id)
                    or self._ledger.capacity_exhausted):
                return None
            generation = ctx.reservation.claim if ctx.reservation else ctx.slot.generation
            minimum = m.submitted.sequence if ctx.slot is None else m.received.sequence
            targets.append(CleanupTarget(ctx.returned_id, generation, False, minimum))
        now = transport.now
        authority = CleanupAuthority(req.identity, ctx.binding, ctx.owner, ctx.epoch,
                                     ctx.cleanup_generation, req.episode, now,
                                     now + TRANSACTION_SECONDS, tuple(targets))
        self._cleanup_started = True
        self._cleanup_transport = transport
        self._cleanup = CleanupGroup(authority, passive_only=req.operation is Operation.CLOSE)
        for event in self._early.values():
            self._cleanup.observe(event, now)
        return authority

    def queue_cleanup(self, transport, identity):
        """Reserve one control request, without bypassing the physical fence."""
        self._check()
        if (transport is not self._cleanup_transport or not transport.recovery_idle
                or not self._cleanup_current()):
            return None
        request = self._cleanup.prepare(identity, self._context.request, transport.now)
        if request is None:
            return None
        try:
            admission = transport.submit(request)
        except Exception:
            self._cleanup.invalidate()
            raise
        if not admission.accepted:
            self._cleanup.terminal(admission.result)
        return admission

    def resolve_cleanup(self, transport):
        """Release only after every exposure has proven retirement and drain."""
        self._check()
        if (transport is not self._cleanup_transport or not transport.recovery_idle
                or not self._cleanup_current() or not self._cleanup.complete(transport.now)):
            return None
        ctx, group = self._context, self._cleanup
        if ctx.slot is not None:
            if self._ledger.unretired != ctx.slot:
                return None
            for target in group.authority.targets:
                if not target.original:
                    if (self._ledger.capacity_exhausted or self._ledger.has_wire_history(
                        ctx.binding.guid, ctx.owner, target.notification_id
                    )):
                        return None
                    self._ledger.record_additional_retirement(ctx.slot, target.notification_id)
            if not self._ledger.record_confirmed_retirement(ctx.slot):
                raise ReconciliationError("retirement ledger mismatch")
        else:
            if (self._ledger.reservation != ctx.reservation
                    or self._ledger.has_wire_history(ctx.binding.guid, ctx.owner, ctx.returned_id)
                    or self._ledger.capacity_exhausted):
                return None
            if not self._ledger.resolve_reservation(
                ctx.reservation, ReservationResolution.EXPOSURE_RETIRED, ctx.returned_id
            ):
                raise ReconciliationError("reservation retirement mismatch")
        outcome = Outcome(ctx.request.identity, OutcomeKind.RECOVERED, ctx.slot,
                          ctx.returned_id or ctx.request.notification_id,
                          reason="all cleanup exposures retired; no acknowledgment authority",
                          episode=ctx.request.episode)
        self._clear()
        return outcome

    @property
    def independent_unresolved(self):
        self._check()
        return self._independent is not None and self._independent.terminal

    @property
    def identity_collision(self):
        self._check()
        return self._identity_collision

    @property
    def shared_identity_fenced(self):
        self._check()
        return self._identity_collision or self._independent_fence

    def take_deferred_kp_outcome(self):
        """At most one genuine Kp closure, independently adjudicated."""
        self._check()
        outcome, self._deferred_kp = self._deferred_kp, None
        if outcome is not None and outcome.dismissal_candidate:
            evidence = outcome.closure_evidence
            snap = self._ledger.snapshot
            if (not self._signal_continuous() or self.shared_identity_fenced
                    or snap.status is not OwnerStatus.KNOWN or snap.binding != evidence.binding
                    or snap.owner != evidence.sender or snap.epoch != evidence.owner_epoch
                    or outcome.episode != self._episode):
                outcome = replace(outcome, dismissal_candidate=False)
        return outcome

    def _independent_close(self, identity, evidence):
        if identity.status is IndependentStatus.RETIRED or identity.continuity_lost:
            return None
        snap = self._ledger.snapshot
        if (self._signal_gap or evidence.binding != identity.binding
                or evidence.owner_epoch != identity.owner_epoch
                or evidence.sequence <= identity.submitted_sequence
                or not evidence.current_owner or not evidence.subscriptions_ready
                or snap.binding != evidence.binding or snap.owner != evidence.sender
                or snap.epoch != evidence.owner_epoch
                or snap.authority_generation != evidence.authority_generation):
            return None
        kind = IndependentKind.CLOSED if evidence.reason in (1, 2, 3) else IndependentKind.UNCERTAIN
        if kind is IndependentKind.CLOSED:
            if not self._ledger.retire_independent(identity):
                return None
        elif identity.status is IndependentStatus.UNCERTAIN:
            return None
        else:
            self._ledger.mark_independent_uncertain(identity)
        return IndependentOutcome(
            TransactionId(identity.binding.session, identity.sequence, identity.ordinal),
            identity.origin, kind, identity.notification_id,
        )

    def _finish_independent(self, publication, outcome, *, late=False):
        if outcome is None:
            return None
        ident = outcome.notification_id
        if outcome.kind is IndependentKind.COLLISION:
            self._identity_collision = True
            entry = self._ledger.independent_entry(publication.binding.guid, publication.owner, ident)
            if entry is not None:
                self._ledger.mark_independent_uncertain(entry)
            slot = self._ledger.unretired
            if slot is not None and slot.wire_key == (publication.binding.guid, publication.owner, ident):
                self._ledger.detach(slot)
                outcome = replace(outcome, kp_conflict=slot)
            self._independent = None
            return outcome
        if outcome.kind is IndependentKind.UNCERTAIN and ident is None:
            # Unknown possible ID can alias any current ID. Preserve this
            # context, never synthesize a Kp episode acknowledgment.
            return outcome
        self._independent = None
        slot = self._ledger.unretired
        if publication.overflow or publication.unsafe:
            self._independent_fence = True
            if slot is not None:
                self._ledger.detach(slot)
            return outcome
        if slot is not None:
            for event in publication.early:
                if (event.binding.guid, event.sender, event.notification_id) != slot.wire_key:
                    continue
                if late or publication.invalidated:
                    self._ledger.detach(slot)
                    self._deferred_kp = Outcome(
                        None, OutcomeKind.UNCERTAIN, slot, slot.notification_id,
                        reason="deferred Kp closure lacks continuity")
                else:
                    self._deferred_kp = self._idle_closure(event)
                break
        return outcome

    def late(self, evidence: RetiredReply):
        """Late mutation reply is cleanup evidence only, never a second terminal."""
        self._check()
        independent = self._independent
        if (type(evidence) is RetiredReply and independent is not None and independent.terminal
                and not independent.unsafe and evidence.identity == independent.request.identity
                and evidence.stage is Stage.MUTATE and evidence.owner == independent.owner
                and independent.mutation is not None and independent.mutation.received is not None
                and independent.mutation.reply == evidence.reply and independent.returned_id is not None):
            ident = independent.returned_id
            if self._ledger.has_wire_history(independent.binding.guid, independent.owner, ident):
                return self._finish_independent(independent, independent.outcome(
                    IndependentKind.COLLISION, ident, "late shared wire identity collision"), late=True)
            try:
                independent.retain(self._ledger, ident, IndependentKind.UNCERTAIN)
            except OwnershipError:
                independent.unsafe = True
                return None
            return self._finish_independent(independent, independent.outcome(
                IndependentKind.LATE_ID, ident, "late identity only; not delivery success"), late=True)
        ctx = self._context
        if (type(evidence) is not RetiredReply or ctx is None or not ctx.terminal
                or ctx.late_reported or evidence.identity != ctx.request.identity
                or evidence.stage is not Stage.MUTATE or evidence.owner != ctx.owner
                or ctx.mutation is None or ctx.mutation.received is None
                or ctx.mutation.reply != evidence.reply):
            return None
        reply = evidence.reply
        if (ctx.request.operation is not Operation.PUBLISH or reply.kind is not ReplyKind.OK
                or type(reply.value) is not int or not 1 <= reply.value <= UINT32_MAX):
            return None
        if ctx.returned_id is not None and ctx.returned_id != reply.value:
            return None
        ctx.returned_id = reply.value
        ctx.late_reported = True
        entry = self._ledger.independent_entry(ctx.binding.guid, ctx.owner, reply.value)
        if entry is not None:
            self._ledger.mark_independent_uncertain(entry)
            self._identity_collision = True
            ctx.cleanup_safe = False
            return Outcome(ctx.request.identity, OutcomeKind.UNCERTAIN, ctx.slot, reply.value,
                           reason="late Kp result collided with independent identity")
        return Outcome(ctx.request.identity, OutcomeKind.CLEANUP_ONLY, ctx.slot,
                       reply.value, reason="retired mutation reply")


class BoundNotificationDriver:
    """Compose a driver with qualified connection, ingress and reconciler.

    The underlying driver exposes .connection. CONNECT must acquire the
    exact already-qualified connection, not silently switch buses. A live
    adapter must establish subscriptions before this composition is used.
    """

    def __init__(self, driver, ingress, reconciler, binding, connection, *, clock=monotonic):
        self._driver = driver
        self._ingress = ingress
        self._reconciler = reconciler
        self._binding = binding
        self._connection = connection
        self._thread = get_ident()
        self._clock = clock

    def bind_executor(self, transport):
        self._reconciler.bind_executor(transport)

    def start(self, stage, request, owner, timeout_ms, done):
        if get_ident() != self._thread:
            raise RuntimeError("bound driver owner context required")
        ticket = None
        submission = None
        if stage is not Stage.CONNECT:
            if self._driver.connection is not self._connection:
                done(WireReply(ReplyKind.ERROR, diagnostic="unqualified connection"))
                return lambda: None
        if stage in (Stage.OWNER_BEFORE, Stage.OWNER_AFTER):
            try:
                ticket = self._ingress.begin_lookup(self._binding, self._connection)
            except Exception:
                done(WireReply(ReplyKind.ERROR, diagnostic="owner lookup gate closed"))
                return lambda: None
        elif stage is Stage.MUTATE:
            try:
                submission = self._reconciler.submitted(request, owner)
            except ReconciliationError:
                done(WireReply(ReplyKind.ERROR, diagnostic="mutation gate closed"))
                return lambda: None
        called = False
        cancelled = False
        deadline = self._clock() + timeout_ms / 1000

        def receive(reply):
            nonlocal called
            if get_ident() != self._thread:
                raise RuntimeError("bound callback owner context required")
            if called:
                return
            called = True
            if self._driver.connection is not self._connection:
                if ticket is not None:
                    self._ingress.abandon_lookup(ticket, self._connection)
                done(WireReply(ReplyKind.ERROR, diagnostic="callback connection mismatch"))
                return
            if type(reply) is not WireReply:
                if ticket is not None:
                    self._ingress.abandon_lookup(ticket, self._connection)
                done(WireReply(ReplyKind.ERROR, diagnostic="invalid bound reply"))
                return
            if stage is Stage.CONNECT:
                if self._ingress.wire_stamp(self._binding, self._connection) is None:
                    reply = WireReply(ReplyKind.ERROR, diagnostic="connection binding invalid")
            elif ticket is not None:
                if cancelled or self._clock() >= deadline:
                    self._ingress.abandon_lookup(ticket, self._connection)
                    done(WireReply(ReplyKind.ERROR, diagnostic="retired owner lookup"))
                    return
                if reply.kind is ReplyKind.NO_OWNER:
                    evidence = OwnerEvidence(OwnerStatus.ABSENT)
                elif reply.kind is ReplyKind.OK:
                    try:
                        evidence = OwnerEvidence(OwnerStatus.KNOWN, reply.value)
                    except ValueError:
                        evidence = OwnerEvidence(OwnerStatus.UNKNOWN)
                        reply = WireReply(ReplyKind.ERROR, diagnostic="invalid owner reply")
                else:
                    evidence = OwnerEvidence(OwnerStatus.UNKNOWN)
                if self._ingress.complete_lookup(ticket, self._connection, evidence) is None:
                    reply = WireReply(ReplyKind.ERROR, diagnostic="stale owner lookup")
            elif submission is not None:
                if not self._reconciler.wire_reply(submission, reply):
                    reply = WireReply(ReplyKind.ERROR, diagnostic="stale mutation callback")
            done(reply)

        try:
            cancel = self._driver.start(stage, request, owner, timeout_ms, receive)
        except Exception:
            if ticket is not None:
                self._ingress.abandon_lookup(ticket, self._connection)
            raise

        def retire():
            nonlocal cancelled
            cancelled = True
            if ticket is not None:
                self._ingress.abandon_lookup(ticket, self._connection)
            cancel()

        return retire
