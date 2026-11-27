"""KPA-04C2A: connection-bound signal ingress and local observation ordering.

This is a simulated-evidence foundation, not a live subscription installer.
The future adapter must obtain real bus identity, register callbacks, confirm
each match rule, and call these methods on the serialized owner context.
No match rule, bus call, popup, alert acknowledgment or persistence here.
Signal evidence is returned directly; no unbounded event backlog is retained.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from threading import get_ident

from .notification_ownership import (
    BusBinding, NotificationOwnership, ObservationTicket, OwnerEvidence, OwnerStatus,
)
from .notification_async_transport import WireStamp
from .notification_transport import DBUS_PATH, DBUS_SERVICE, INTERFACE, PATH, SERVICE


UINT32_MAX = (1 << 32) - 1


class IngressError(RuntimeError):
    """Ingress authority or readiness cannot be established."""


class SignalKind(str, Enum):
    OWNER = "owner"
    CLOSE = "close"


def _positive(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f"invalid {name}")


def _uint(value, name, minimum=0):
    if type(value) is not int or not minimum <= value <= UINT32_MAX:
        raise ValueError(f"invalid {name}")


def _unique(value):
    return (type(value) is str and len(value) <= 255
            and re.fullmatch(r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", value) is not None)


def _optional_unique(value):
    if value is not None and not _unique(value):
        raise ValueError("invalid unique owner")


@dataclass(frozen=True, slots=True)
class SubscriptionTicket:
    binding: BusBinding
    kind: SignalKind

    def __post_init__(self):
        if type(self.binding) is not BusBinding or type(self.kind) is not SignalKind:
            raise ValueError("invalid subscription ticket")


@dataclass(frozen=True, slots=True)
class LookupTicket:
    binding: BusBinding
    sequence: int
    observation: ObservationTicket

    def __post_init__(self):
        if (type(self.binding) is not BusBinding
                or type(self.observation) is not ObservationTicket
                or self.observation.binding != self.binding):
            raise ValueError("invalid lookup binding")
        _positive(self.sequence, "ingress sequence")


@dataclass(frozen=True, slots=True)
class LookupResult:
    ticket: LookupTicket
    sequence: int
    evidence: OwnerEvidence

    def __post_init__(self):
        if type(self.ticket) is not LookupTicket or type(self.evidence) is not OwnerEvidence:
            raise ValueError("invalid lookup result")
        _positive(self.sequence, "ingress sequence")
        if self.sequence <= self.ticket.sequence:
            raise ValueError("invalid lookup ordering")


@dataclass(frozen=True, slots=True)
class OwnerChange:
    binding: BusBinding
    sequence: int
    observation: ObservationTicket
    old: str | None
    new: str | None
    chain_consistent: bool
    evidence: OwnerEvidence

    def __post_init__(self):
        if (type(self.binding) is not BusBinding
                or type(self.observation) is not ObservationTicket
                or self.observation.binding != self.binding
                or type(self.evidence) is not OwnerEvidence
                or type(self.chain_consistent) is not bool):
            raise ValueError("invalid owner-change evidence")
        _positive(self.sequence, "ingress sequence")
        _optional_unique(self.old)
        _optional_unique(self.new)
        if self.old == self.new:
            raise ValueError("owner-change must change owner")
        expected = (OwnerStatus.KNOWN if self.new is not None else OwnerStatus.ABSENT)
        if self.chain_consistent:
            if self.evidence.status is not expected or self.evidence.owner != self.new:
                raise ValueError("inconsistent transition evidence")
        elif self.evidence.status is not OwnerStatus.UNKNOWN:
            raise ValueError("unqualified chain cannot establish an owner")


@dataclass(frozen=True, slots=True)
class CloseEvidence:
    binding: BusBinding
    sequence: int
    sender: str
    notification_id: int
    reason: int
    owner_epoch: int
    authority_generation: int
    current_owner: bool
    subscriptions_ready: bool

    def __post_init__(self):
        if type(self.binding) is not BusBinding or not _unique(self.sender):
            raise ValueError("invalid close provenance")
        _positive(self.sequence, "ingress sequence")
        _uint(self.notification_id, "notification ID", 1)
        _uint(self.reason, "close reason")
        for value in (self.owner_epoch, self.authority_generation):
            if type(value) is not int or value < 0:
                raise ValueError("invalid ownership generation")
        if type(self.current_owner) is not bool or type(self.subscriptions_ready) is not bool:
            raise ValueError("invalid qualification flags")


@dataclass(frozen=True, slots=True)
class IngressFault:
    binding: BusBinding
    sequence: int
    kind: SignalKind
    diagnostic: str

    def __post_init__(self):
        if type(self.binding) is not BusBinding or type(self.kind) is not SignalKind:
            raise ValueError("invalid fault provenance")
        _positive(self.sequence, "ingress sequence")
        if type(self.diagnostic) is not str or not 1 <= len(self.diagnostic) <= 128:
            raise ValueError("invalid fault diagnostic")


@dataclass(frozen=True, slots=True)
class SubscriptionRetirement:
    binding: BusBinding
    local_handles: tuple[int, ...]
    confirmed_matches: tuple[SignalKind, ...]
    unresolved_matches: tuple[SignalKind, ...] = ()

    def __post_init__(self):
        if type(self.binding) is not BusBinding or type(self.local_handles) is not tuple:
            raise ValueError("invalid retirement")
        if len(self.local_handles) > 2 or len(set(self.local_handles)) != len(self.local_handles):
            raise ValueError("invalid local handles")
        for handle in self.local_handles:
            _positive(handle, "local handle")
        if (type(self.confirmed_matches) is not tuple
                or len(self.confirmed_matches) > 2
                or any(type(kind) is not SignalKind for kind in self.confirmed_matches)
                or len(set(self.confirmed_matches)) != len(self.confirmed_matches)):
            raise ValueError("invalid match retirement")
        if (type(self.unresolved_matches) is not tuple
                or any(type(kind) is not SignalKind for kind in self.unresolved_matches)
                or len(set(self.unresolved_matches)) != len(self.unresolved_matches)
                or set(self.unresolved_matches) & set(self.confirmed_matches)
                or len(self.unresolved_matches) + len(self.confirmed_matches) > 2):
            raise ValueError("invalid unresolved match retirement")


class NotificationSignalIngress:
    """Owner-context ingress; only qualified observations reach the ledger.

    The caller must associate callbacks with the actual connection object
    and original binding/ticket at registration or lookup start. A fresh
    ticket must never be minted to rehabilitate a delayed callback.

    Local subscription handles and successful match acknowledgments are
    independent evidence. The caller must qualify those acknowledgments
    through a future asynchronous live adapter. Retirement returns cleanup
    obligations, not proof that Gio has unsubscribed or removed match rules.
    """

    def __init__(self, ownership: NotificationOwnership):
        if type(ownership) is not NotificationOwnership:
            raise ValueError("notification ownership required")
        self._ownership = ownership
        self._owner_thread = get_ident()
        self._binding: BusBinding | None = None
        self._connection = None
        self._sequence = 0
        self._handles: dict[SignalKind, int] = {}
        self._matches: set[SignalKind] = set()
        self._pending_matches: set[SignalKind] = set()
        self._pending: LookupTicket | None = None
        self._baseline = False
        self._faulted = False
        self._historical_sender: str | None = None
        self._signal_count = 0
        self._latest_signal: OwnerChange | CloseEvidence | IngressFault | None = None

    def _check_owner(self):
        if get_ident() != self._owner_thread:
            raise RuntimeError("signal ingress owner context required")

    def _next(self):
        self._sequence += 1
        return self._sequence

    @staticmethod
    def _connection_matches(connection, binding):
        try:
            return (connection is not None and not connection.is_closed()
                    and connection.get_guid() == binding.guid
                    and connection.get_unique_name() == binding.client)
        except Exception:
            return False

    def _same(self, binding, connection):
        return (self._binding is not None and type(binding) is BusBinding
                and binding == self._binding and connection is self._connection)

    def _live(self, binding, connection):
        return (self._same(binding, connection)
                and self._connection_matches(connection, binding)
                and self._ownership.snapshot.binding == binding)

    @property
    def subscriptions_ready(self):
        self._check_owner()
        return (self._binding is not None and not self._faulted
                and self._live(self._binding, self._connection)
                and len(self._handles) == len(self._matches) == 2)

    @property
    def mutation_ready(self):
        self._check_owner()
        return (self.subscriptions_ready and self._baseline
                and self._pending is None
                and self._ownership.snapshot.status is OwnerStatus.KNOWN)

    def wire_stamp(self, binding: BusBinding, connection):
        """Allocate local order only for the original current live connection.

        No stale callback may acquire a new binding or impersonate a new call.
        """
        self._check_owner()
        if not self._live(binding, connection):
            return None
        return WireStamp(binding, self._next())

    def watch_historical_sender(self, binding: BusBinding, connection, sender: str):
        """One bounded cleanup-only sender, derived by the reconciliation owner.

        The caller must bind sender to a retained slot or unresolved claim.
        This method grants no acknowledgment or current-owner authority.
        """
        self._check_owner()
        if not self._live(binding, connection):
            return False
        if sender is not None:
            if not _unique(sender):
                raise ValueError("invalid historical sender")
            slot = self._ownership.unretired
            claim = self._ownership.reservation
            if not (
                (slot is not None and slot.bus_guid == binding.guid
                 and slot.client == binding.client and slot.owner == sender)
                or (claim is not None and claim.binding.guid == binding.guid
                    and claim.binding.client == binding.client and claim.owner == sender)
            ):
                return False
        self._historical_sender = sender
        return True

    def _record_signal(self, event):
        self._signal_count += 1
        self._latest_signal = event
        return event

    @property
    def signal_count(self):
        self._check_owner()
        return self._signal_count

    @property
    def latest_signal(self):
        """One bounded evidence reference, not a backlog or replay queue."""
        self._check_owner()
        return self._latest_signal

    @property
    def sequence(self):
        self._check_owner()
        return self._sequence

    @property
    def pending_lookup(self):
        self._check_owner()
        return self._pending

    def attach(self, binding: BusBinding, connection):
        """Bind qualified connection identity; require explicit prior retirement."""
        self._check_owner()
        if self._binding is not None:
            raise IngressError("retire existing binding before attach")
        if type(binding) is not BusBinding or not self._connection_matches(connection, binding):
            raise IngressError("connection identity not qualified")
        if not self._ownership.bind_bus(binding):
            raise IngressError("stale binding generation")
        self._binding = binding
        self._connection = connection
        self._handles.clear()
        self._matches.clear()
        self._pending_matches.clear()
        self._pending = None
        self._baseline = False
        self._faulted = False
        self._historical_sender = None
        self._latest_signal = None
        return tuple(SubscriptionTicket(binding, kind) for kind in SignalKind)

    def register_local(self, ticket: SubscriptionTicket, connection, handle: int):
        """Record a caller-qualified local callback registration, not readiness."""
        self._check_owner()
        _positive(handle, "subscription handle")
        if (type(ticket) is not SubscriptionTicket
                or not self._live(ticket.binding, connection) or self._faulted):
            return False
        if ticket.kind in self._handles or handle in self._handles.values():
            return False
        self._handles[ticket.kind] = handle
        return True

    def begin_match(self, ticket: SubscriptionTicket, connection, handle: int):
        """Reserve exactly one external AddMatch attempt before submission.

        The adapter must retain this obligation even if submission raises:
        an attempted rule can remain installed without a received reply.
        """
        self._check_owner()
        _positive(handle, "subscription handle")
        if (type(ticket) is not SubscriptionTicket
                or not self._live(ticket.binding, connection) or self._faulted
                or self._handles.get(ticket.kind) != handle
                or ticket.kind in self._matches or ticket.kind in self._pending_matches):
            return False
        self._pending_matches.add(ticket.kind)
        return True

    def confirm_match(self, ticket: SubscriptionTicket, connection, handle: int):
        """Admit explicit successful match readiness for this reserved attempt."""
        self._check_owner()
        _positive(handle, "subscription handle")
        if (type(ticket) is not SubscriptionTicket
                or not self._live(ticket.binding, connection) or self._faulted
                or self._handles.get(ticket.kind) != handle
                or ticket.kind not in self._pending_matches):
            return False
        self._pending_matches.remove(ticket.kind)
        self._matches.add(ticket.kind)
        return True

    def _unknown(self):
        self._baseline = False
        self._pending = None
        ticket = self._ownership.begin_observation(self._binding)
        evidence = OwnerEvidence(OwnerStatus.UNKNOWN)
        if not self._ownership.observe(ticket, evidence):
            raise IngressError("owner observation superseded during ingress")
        return ticket

    def fail_subscription(self, ticket: SubscriptionTicket, connection):
        """Failed readiness or observed subscription loss revokes the binding gate."""
        self._check_owner()
        if (type(ticket) is not SubscriptionTicket
                or not self._live(ticket.binding, connection) or self._faulted):
            return False
        self._faulted = True
        self._unknown()
        return True

    def begin_lookup(self, binding: BusBinding, connection):
        """Mint one lookup ticket at call initiation, not completion."""
        self._check_owner()
        if not self._live(binding, connection) or not self.subscriptions_ready:
            raise IngressError("owner lookup requires ready current subscriptions")
        self._baseline = False
        observation = self._ownership.begin_observation(binding)
        ticket = LookupTicket(binding, self._next(), observation)
        self._pending = ticket
        return ticket

    def complete_lookup(self, ticket: LookupTicket, connection, evidence: OwnerEvidence):
        """Admit a qualified typed reply only to its original pending ticket."""
        self._check_owner()
        if type(ticket) is not LookupTicket or type(evidence) is not OwnerEvidence:
            raise ValueError("invalid lookup completion")
        if (not self._live(ticket.binding, connection) or not self.subscriptions_ready
                or ticket != self._pending):
            return None
        self._pending = None
        # A lookup alone cannot prove uninterrupted signal coverage.
        if evidence.continuity_confirmed:
            evidence = OwnerEvidence(evidence.status, evidence.owner)
        if not self._ownership.observe(ticket.observation, evidence):
            self._baseline = False
            return None
        self._baseline = evidence.status is OwnerStatus.KNOWN
        return LookupResult(ticket, self._next(), evidence)

    def abandon_lookup(self, ticket: LookupTicket, connection):
        """Retire a pending lookup before cancellation or deadline failure.

        A later callback cannot establish owner continuity or restore readiness.
        """
        self._check_owner()
        if (type(ticket) is not LookupTicket or ticket != self._pending
                or not self._same(ticket.binding, connection)):
            return False
        self._unknown()
        return True

    @staticmethod
    def _payload(parameters, signature, length):
        try:
            if parameters.get_type_string() != signature:
                return None
            value = parameters.unpack()
            if type(value) is not tuple or len(value) != length:
                return None
            return value
        except Exception:
            return None

    def _fault(self, kind, diagnostic):
        # A malformed authenticated message can hide a relevant transition.
        # Fail closed until the next explicitly qualified binding. No claim
        # of external retirement is made, and no signal history is queued.
        self._faulted = True
        self._unknown()
        return self._record_signal(IngressFault(self._binding, self._next(), kind, diagnostic))

    def owner_changed(self, ticket: SubscriptionTicket, connection, sender, path,
                      interface, member, parameters):
        """Validate and ingest a bus-daemon NameOwnerChanged callback."""
        self._check_owner()
        if (type(ticket) is not SubscriptionTicket or ticket.kind is not SignalKind.OWNER
                or not self._live(ticket.binding, connection)
                or ticket.kind not in self._handles or self._faulted):
            return None
        if (sender, path, interface, member) != (
            DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE, "NameOwnerChanged"
        ):
            return None
        value = self._payload(parameters, "(sss)", 3)
        if value is None or any(type(item) is not str for item in value):
            return self._fault(SignalKind.OWNER, "malformed owner signal")
        name, old, new = value
        if name != SERVICE:
            return None
        if ((old != "" and not _unique(old)) or (new != "" and not _unique(new))
                or old == new):
            return self._fault(SignalKind.OWNER, "invalid owner transition")
        old, new = old or None, new or None
        snapshot = self._ownership.snapshot
        chain = self.subscriptions_ready and (
            (snapshot.status is OwnerStatus.KNOWN and snapshot.owner == old)
            or (snapshot.status is OwnerStatus.ABSENT and old is None)
        )
        # Any authenticated service transition invalidates an in-flight
        # lookup, including duplicates or a contradictory old-owner chain.
        self._pending = None
        self._baseline = False
        observation = self._ownership.begin_observation(ticket.binding)
        if not chain:
            evidence = OwnerEvidence(OwnerStatus.UNKNOWN)
        elif new is None:
            evidence = OwnerEvidence(OwnerStatus.ABSENT)
        else:
            evidence = OwnerEvidence(OwnerStatus.KNOWN, new)
        if not self._ownership.observe(observation, evidence):
            raise IngressError("owner signal observation superseded")
        return self._record_signal(OwnerChange(
            ticket.binding, self._next(), observation, old, new, chain, evidence))

    def notification_closed(self, ticket: SubscriptionTicket, connection, sender,
                            path, interface, member, parameters):
        """Return provenance-qualified closure evidence, never retire/ack a slot.

        Closures from the last confirmed owner while ownership is unknown
        are explicitly non-current evidence; C2B must adjudicate exposure.
        All other foreign senders are ignored.
        """
        self._check_owner()
        if (type(ticket) is not SubscriptionTicket or ticket.kind is not SignalKind.CLOSE
                or not self._live(ticket.binding, connection)
                or ticket.kind not in self._handles or self._faulted):
            return None
        if (path, interface, member) != (PATH, INTERFACE, "NotificationClosed"):
            return None
        snapshot = self._ownership.snapshot
        if not _unique(sender) or sender not in (
            snapshot.last_confirmed_owner, self._historical_sender
        ):
            return None
        historical_only = sender != snapshot.last_confirmed_owner
        value = self._payload(parameters, "(uu)", 2)
        if value is None:
            if historical_only:
                return None
            return self._fault(SignalKind.CLOSE, "malformed close signal")
        try:
            notification_id, reason = value
            _uint(notification_id, "notification ID", 1)
            _uint(reason, "close reason")
        except ValueError:
            if historical_only:
                return None
            return self._fault(SignalKind.CLOSE, "invalid close payload")
        return self._record_signal(CloseEvidence(
            ticket.binding, self._next(), sender, notification_id, reason,
            snapshot.epoch, snapshot.authority_generation,
            snapshot.status is OwnerStatus.KNOWN and snapshot.owner == sender,
            self.subscriptions_ready,
        ))

    def retire(self, binding: BusBinding, connection):
        """Invalidate callback authority before handing cleanup to the adapter.

        Also callable for a closed connection: it uses original object and
        binding identity, not live status. The shared connection is not closed.
        """
        self._check_owner()
        if not self._same(binding, connection):
            return None
        result = SubscriptionRetirement(
            binding, tuple(self._handles.values()),
            tuple(kind for kind in SignalKind if kind in self._matches),
            tuple(kind for kind in SignalKind if kind in self._pending_matches),
        )
        if self._ownership.snapshot.binding == binding:
            self._unknown()
        self._binding = None
        self._connection = None
        self._pending = None
        self._baseline = False
        self._faulted = False
        self._historical_sender = None
        self._latest_signal = None
        self._handles.clear()
        self._matches.clear()
        self._pending_matches.clear()
        return result
