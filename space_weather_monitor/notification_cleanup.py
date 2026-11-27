"""KPA-04C2C1 restricted cleanup authority; offline composition only."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import re
from threading import get_ident

from .notification_async_transport import (
    BoundMutation, Exposure, NotificationRequest, Operation, ReplyKind, Status, TransactionId,
    TransactionResult, TRANSACTION_SECONDS, WireReply,
)
from .notification_ownership import BusBinding
from .notification_signal_ingress import CloseEvidence


@dataclass(frozen=True, slots=True)
class CleanupTarget:
    notification_id: int
    generation: int
    original: bool
    minimum_sequence: int

    def __post_init__(self):
        if (type(self.notification_id) is not int or not 1 <= self.notification_id <= 0xffffffff
                or type(self.generation) is not int or self.generation <= 0
                or type(self.original) is not bool
                or type(self.minimum_sequence) is not int or self.minimum_sequence <= 0):
            raise ValueError("invalid cleanup target")


@dataclass(frozen=True, slots=True)
class CleanupAuthority:
    origin: TransactionId
    binding: BusBinding
    owner: str
    epoch: int
    generation: int
    episode: int
    started_at: float
    deadline: float
    targets: tuple[CleanupTarget, ...]

    def __post_init__(self):
        if (type(self.origin) is not TransactionId or type(self.binding) is not BusBinding
                or self.origin.session != self.binding.session
                or type(self.owner) is not str or len(self.owner) > 255
                or re.fullmatch(r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", self.owner) is None
                or any(type(x) is not int or x <= 0 for x in (self.epoch, self.generation, self.episode))
                or type(self.targets) is not tuple or not 1 <= len(self.targets) <= 2
                or any(type(t) is not CleanupTarget for t in self.targets)
                or len({t.notification_id for t in self.targets}) != len(self.targets)
                or any(type(t) not in (int, float) or not isfinite(t) or t < 0
                       for t in (self.started_at, self.deadline))
                or self.deadline != self.started_at + TRANSACTION_SECONDS):
            raise ValueError("invalid cleanup authority")


class CleanupGroup:
    """At most one attempt per ID, one shared absolute deadline.

    The reconciler supplies only authenticated, already consumed signals.
    Method results are never retirement proof. No callback is invoked here.
    """
    def __init__(self, authority: CleanupAuthority, *, passive_only=False):
        if type(authority) is not CleanupAuthority or type(passive_only) is not bool:
            raise ValueError("invalid cleanup group")
        self.authority = authority
        self._thread = get_ident()
        self.passive_only = passive_only
        self._attempted = set()
        self._closed = {}
        self._blocked = set()
        self.pending = None
        self.mutation = None
        self.failed = False

    def _check(self):
        if get_ident() != self._thread:
            raise RuntimeError("cleanup owner context required")

    def target(self, ident):
        self._check()
        return next((t for t in self.authority.targets if t.notification_id == ident), None)

    def block(self, ident):
        self._check()
        if self.target(ident) is not None:
            self._blocked.add(ident)
            self._closed.pop(ident, None)

    def invalidate(self):
        self._check()
        self.failed = True

    def observe(self, event, now):
        self._check()
        a = self.authority
        if self.failed or now >= a.deadline or type(event) is not CloseEvidence:
            return False
        t = self.target(event.notification_id)
        if (t is None or t.notification_id in self._blocked or event.binding != a.binding
                or event.sender != a.owner or event.owner_epoch != a.epoch
                or not event.current_owner or not event.subscriptions_ready):
            return False
        if event.sequence <= t.minimum_sequence or event.reason not in (1, 2, 3):
            # A closure before a replacement reply is ambiguous. Never
            # send a close to an ID that might already have been recycled.
            self.block(t.notification_id)
            return False
        old = self._closed.get(t.notification_id)
        if old is not None:
            if old.reason != event.reason:
                self.block(t.notification_id)
            return False
        self._closed[t.notification_id] = event
        return True

    @property
    def retired_ids(self):
        self._check()
        return tuple(self._closed)

    def complete(self, now):
        self._check()
        return (not self.failed and now < self.authority.deadline and self.pending is None
                and len(self._closed) == len(self.authority.targets))

    def prepare(self, identity, original, now):
        self._check()
        a = self.authority
        if (self.failed or self.passive_only or self.pending is not None
                or now >= a.deadline or type(identity) is not TransactionId
                or identity.session != a.binding.session
                or type(original) is not NotificationRequest or original.identity != a.origin
                or (identity.sequence, identity.ordinal) <= (a.origin.sequence, a.origin.ordinal)):
            return None
        t = next((t for t in a.targets if t.notification_id not in self._closed
                  and t.notification_id not in self._attempted
                  and t.notification_id not in self._blocked), None)
        if t is None:
            return None
        req = NotificationRequest(
            identity, Operation.CLOSE, "control", "kp_cleanup", now,
            original.config_revision, original.snapshot_generation,
            episode=a.episode, expected_owner=a.owner, owner_epoch=a.epoch,
            slot_generation=t.generation, notification_id=t.notification_id,
            cleanup_deadline=a.deadline, cleanup_origin=a.origin,
        )
        self._attempted.add(t.notification_id)
        self.pending = req
        self.mutation = None
        return req

    def authorizes(self, request, owner, now):
        self._check()
        return (not self.failed and now < self.authority.deadline
                and self.pending is not None and request == self.pending
                and owner == self.authority.owner and self.mutation is None
                and request.notification_id not in self._closed
                and request.notification_id not in self._blocked)

    def submitted(self, request, stamp, now):
        self._check()
        if not self.authorizes(request, self.authority.owner, now) or stamp.binding != self.authority.binding:
            raise RuntimeError("cleanup not authorized")
        self.mutation = BoundMutation(request.identity, self.authority.owner, stamp)
        return self.mutation

    def reply(self, submission, stamp, reply):
        self._check()
        if (self.mutation is None or self.mutation != submission or submission.received is not None
                or type(reply) is not WireReply):
            return False
        self.mutation = BoundMutation(submission.identity, submission.owner,
                                      submission.submitted, stamp, reply)
        return True

    def terminal(self, result):
        self._check()
        req = self.pending
        if type(result) is not TransactionResult or req is None or req.identity != result.identity:
            return False
        if (result.operation != Operation.CLOSE or result.requested_id != req.notification_id
                or result.owner_epoch != req.owner_epoch or result.slot_generation != req.slot_generation
                or result.admitted_at != req.admitted_at):
            self.invalidate()
        if result.exposure is not Exposure.NOT_SENT:
            if (result.status is not Status.COMPLETED or self.mutation is None
                    or self.mutation.received is None
                    or self.mutation.reply.kind is not ReplyKind.OK
                    or self.mutation.reply.value is not None
                    or result.owner_before != self.authority.owner
                    or result.owner_after != self.authority.owner):
                # A retired client callback alone cannot prove that a sent
                # CloseNotification cannot execute later on the daemon.
                self.invalidate()
        elif self.mutation is not None:
            self.invalidate()
        # Keep closure evidence separately; the reconciler also checks drain.
        self.pending = None
        self.mutation = None
        return True
