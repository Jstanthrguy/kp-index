"""KPA-04C2C2: independent publication authority, no Kp lifecycle access."""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from threading import get_ident

from .notification_async_transport import (
    BoundMutation, Exposure, NotificationRequest, Operation, ReplyKind, Status,
    TransactionId, TransactionResult, WireReply, WireStamp,
)
from .notification_ownership import (
    BusBinding, IndependentIdentity, IndependentStatus, NotificationOwnership,
    OwnerStatus, OwnershipError, SlotIdentity,
)
from .notification_signal_ingress import CloseEvidence

EARLY_CAPACITY = 32


class IndependentKind(str, Enum):
    PUBLISHED = "independent_published"
    CLOSED = "independent_closed"
    NOT_SENT = "independent_not_sent"
    UNCERTAIN = "independent_uncertain"
    COLLISION = "independent_collision"
    LATE_ID = "independent_late_identity"


def independent_origin(request):
    """Exact allowed origin/shape, not inferred from arbitrary text or ID."""
    if type(request) is not NotificationRequest:
        return None
    if (request.operation is not Operation.PUBLISH or request.notification_id
            or request.episode is not None or request.kp_class is not None
            or request.expected_owner is not None or request.owner_epoch is not None
            or request.slot_generation is not None or request.cleanup_deadline is not None):
        return None
    if request.origin == "production" and request.kind == "official_alert" and request.official_key:
        return "official"
    if request.origin == "manual" and request.kind == "test" and not request.official_key:
        return "manual"
    return None


@dataclass(frozen=True, slots=True)
class IndependentOutcome:
    identity: TransactionId
    origin: str
    kind: IndependentKind
    notification_id: int | None = None
    detail: str = ""
    kp_conflict: SlotIdentity | None = None

    def __post_init__(self):
        if (type(self.identity) is not TransactionId or self.origin not in ("official", "manual")
                or type(self.kind) is not IndependentKind or type(self.detail) is not str
                or len(self.detail) > 256):
            raise ValueError("invalid independent outcome")
        if self.notification_id is not None and (
            type(self.notification_id) is not int or not 1 <= self.notification_id <= 0xffffffff
        ):
            raise ValueError("invalid independent ID")
        if self.kp_conflict is not None and (
            type(self.kp_conflict) is not SlotIdentity or self.kind is not IndependentKind.COLLISION
        ):
            raise ValueError("invalid shared identity conflict")


class IndependentPublication:
    """One publication, bounded early evidence, no independent close requests.

    A known distinct ID may be retained uncertain without fencing an unrelated
    Kp slot. Unknown identity or collision requires shared containment. The
    reconciler owns signal consumption, connection checks and Kp decisions.
    """
    def __init__(self, request: NotificationRequest, ledger: NotificationOwnership,
                 binding: BusBinding, owner: str):
        origin = independent_origin(request)
        snap = ledger.snapshot
        if (origin is None or request.identity.session != binding.session
                or snap.binding != binding or snap.status is not OwnerStatus.KNOWN
                or snap.owner != owner or ledger.capacity_exhausted):
            raise OwnershipError("independent publication not qualified")
        self.request = request
        self.origin = origin
        self.binding = binding
        self.owner = owner
        self.epoch = snap.epoch
        self.generation = snap.authority_generation
        self.initial_generation = snap.authority_generation
        self.mutation: BoundMutation | None = None
        self.invalidated = False
        self.overflow = False
        self.terminal = False
        self.unsafe = False
        self._early: dict[int, CloseEvidence] = {}
        self._thread = get_ident()

    def _check(self):
        if get_ident() != self._thread:
            raise RuntimeError("independent publication owner context required")

    @property
    def early(self):
        self._check()
        return tuple(self._early.values())

    def current(self, ledger):
        self._check()
        s = ledger.snapshot
        return (not self.invalidated and not self.overflow and s.binding == self.binding
                and s.status is OwnerStatus.KNOWN and s.owner == self.owner
                and s.epoch == self.epoch and s.authority_generation == self.generation)

    def submit(self, stamp):
        self._check()
        if (self.terminal or self.invalidated or self.mutation is not None
                or type(stamp) is not WireStamp or stamp.binding != self.binding):
            raise OwnershipError("independent submission not qualified")
        self.mutation = BoundMutation(self.request.identity, self.owner, stamp)
        return self.mutation

    def reply(self, submission, stamp, reply):
        self._check()
        if (self.mutation is None or self.mutation is not submission
                or submission.received is not None or type(reply) is not WireReply
                or type(stamp) is not WireStamp or stamp.binding != self.binding):
            return False
        self.mutation = replace(submission, received=stamp, reply=reply)
        return True

    @property
    def returned_id(self):
        self._check()
        m = self.mutation
        if m is None or m.received is None or m.reply.kind is not ReplyKind.OK:
            return None
        value = m.reply.value
        return value if type(value) is int and 1 <= value <= 0xffffffff else None

    def closure(self, event):
        self._check()
        if (type(event) is not CloseEvidence or event.binding != self.binding
                or event.sender != self.owner or self.mutation is None
                or event.sequence <= self.mutation.submitted.sequence):
            return
        old = self._early.get(event.notification_id)
        if old is not None:
            if old.reason != event.reason:
                self.invalidated = True
            return
        if len(self._early) >= EARLY_CAPACITY:
            self.overflow = True
            self.invalidated = True
            return
        self._early[event.notification_id] = event

    def matching_close(self, ident):
        self._check()
        e = self._early.get(ident)
        if (e is not None and not self.invalidated and not self.overflow
                and e.current_owner and e.subscriptions_ready and e.owner_epoch == self.epoch
                and self.initial_generation <= e.authority_generation <= self.generation
                and e.reason in (1, 2, 3)):
            return e
        return None

    def finish(self, result, ledger, current):
        self._check()
        if (self.terminal or type(result) is not TransactionResult
                or result.identity != self.request.identity):
            return None
        self.terminal = True
        r = self.request
        if (result.operation is not Operation.PUBLISH or result.requested_id != 0
                or result.admitted_at != r.admitted_at or result.owner_epoch is not None
                or result.slot_generation is not None):
            self.invalidated = True
            self.unsafe = True
            return self.outcome(IndependentKind.UNCERTAIN, detail="terminal identity mismatch")
        if result.exposure is Exposure.NOT_SENT and self.mutation is None:
            return self.outcome(IndependentKind.NOT_SENT)
        ident = self.returned_id
        if (result.exposure is Exposure.NOT_SENT or
                (result.returned_id is not None and result.returned_id != ident)):
            self.invalidated = True
            self.unsafe = True
            return self.outcome(IndependentKind.UNCERTAIN, detail="contradictory wire exposure")
        if ident is None:
            return self.outcome(IndependentKind.UNCERTAIN, detail="unresolved independent identity")
        if ledger.has_wire_history(self.binding.guid, self.owner, ident):
            return self.outcome(IndependentKind.COLLISION, ident, "shared wire identity collision")
        qualified = (current and self.current(ledger) and result.status is Status.COMPLETED
                     and result.returned_id == ident and result.owner_before == self.owner
                     and result.owner_after == self.owner)
        early = self._early.get(ident)
        if early is not None and self.matching_close(ident) is None:
            qualified = False
        kind = (IndependentKind.CLOSED if qualified and early is not None else
                IndependentKind.PUBLISHED if qualified else IndependentKind.UNCERTAIN)
        self.retain(ledger, ident, kind)
        return self.outcome(kind, ident)

    def retain(self, ledger, ident, kind):
        self._check()
        status = {IndependentKind.CLOSED: IndependentStatus.RETIRED,
                  IndependentKind.PUBLISHED: IndependentStatus.PUBLISHED}.get(
                      kind, IndependentStatus.UNCERTAIN)
        return ledger.record_independent(IndependentIdentity(
            self.binding, self.owner, self.epoch, ident, self.origin,
            self.request.identity.sequence, self.request.identity.ordinal,
            self.mutation.submitted.sequence, status,
            continuity_lost=(status is IndependentStatus.UNCERTAIN and not self.current(ledger)),
        ))

    def outcome(self, kind, ident=None, detail=""):
        return IndependentOutcome(self.request.identity, self.origin, kind, ident, detail)
