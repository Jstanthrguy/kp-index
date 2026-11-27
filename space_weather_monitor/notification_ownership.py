"""KPA-04C1: deterministic, process-local notification identity ownership.

This ledger is not a D-Bus transport or alert policy. Its sole caller owns
serialized observations and must qualify external evidence before supplying it.
It does not infer popup closure from bus/daemon loss, or infer delivery from
a method reply. Signal authentication, in-flight reconciliation, independent
notification tracking and persistent uncertainty belong to subsequent gates.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import re
from threading import get_ident


LEDGER_CAPACITY = 1024
UINT32_MAX = (1 << 32) - 1


class OwnershipError(RuntimeError):
    """Requested authority cannot be established."""


class OwnerStatus(str, Enum):
    UNINITIALIZED = "uninitialized"
    KNOWN = "known"
    UNKNOWN = "unknown"
    ABSENT = "absent"


class SlotStatus(str, Enum):
    ACTIVE = "active"
    RETIRING = "retiring"
    DETACHED = "detached"
    RETIRED = "retired"


class ReservationResolution(str, Enum):
    NOT_SENT = "not_sent"
    EXPOSURE_RETIRED = "exposure_retired"


def _text(value, name):
    if type(value) is not str or not value:
        raise ValueError(f"invalid {name}")


def _int(value, name, minimum=1, maximum=None):
    if type(value) is not int or value < minimum or (
        maximum is not None and value > maximum
    ):
        raise ValueError(f"invalid {name}")


def _guid(value):
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise ValueError("invalid canonical bus GUID")


def _unique(value):
    if (
        type(value) is not str or len(value) > 255
        or re.fullmatch(r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", value) is None
    ):
        raise ValueError("invalid D-Bus unique name")


@dataclass(frozen=True, slots=True)
class BusBinding:
    """Qualified connection binding; generation is minted by the bus owner."""
    session: str
    generation: int
    guid: str
    client: str

    def __post_init__(self):
        _text(self.session, "session")
        _int(self.generation, "binding generation")
        _guid(self.guid)
        _unique(self.client)


@dataclass(frozen=True, slots=True)
class ObservationTicket:
    binding: BusBinding
    sequence: int

    def __post_init__(self):
        if type(self.binding) is not BusBinding:
            raise ValueError("invalid binding")
        _int(self.sequence, "observation sequence")


@dataclass(frozen=True, slots=True)
class OwnerEvidence:
    status: OwnerStatus
    owner: str | None = None
    continuity_confirmed: bool = False

    def __post_init__(self):
        if type(self.status) is not OwnerStatus or self.status is OwnerStatus.UNINITIALIZED:
            raise ValueError("invalid observation status")
        if self.status is OwnerStatus.KNOWN:
            _unique(self.owner)
        elif self.owner is not None:
            raise ValueError("non-known observation cannot assert an owner")
        if type(self.continuity_confirmed) is not bool or (
            self.continuity_confirmed and self.status is not OwnerStatus.KNOWN
        ):
            raise ValueError("invalid continuity evidence")


@dataclass(frozen=True, slots=True)
class OwnerSnapshot:
    binding: BusBinding | None
    status: OwnerStatus
    owner: str | None
    last_confirmed_owner: str | None
    epoch: int
    authority_generation: int

    def __post_init__(self):
        if self.binding is not None and type(self.binding) is not BusBinding:
            raise ValueError("invalid binding")
        if type(self.status) is not OwnerStatus:
            raise ValueError("invalid owner status")
        if self.status is OwnerStatus.KNOWN:
            _unique(self.owner)
            if self.owner != self.last_confirmed_owner or self.binding is None:
                raise ValueError("inconsistent known owner")
        elif self.owner is not None:
            raise ValueError("non-known owner snapshot")
        if self.last_confirmed_owner is not None:
            _unique(self.last_confirmed_owner)
        _int(self.epoch, "epoch", 0)
        _int(self.authority_generation, "authority generation", 0)


@dataclass(frozen=True, slots=True)
class SlotIdentity:
    session: str
    bus_guid: str
    client: str
    owner: str
    owner_epoch: int
    notification_id: int
    generation: int
    episode: int

    def __post_init__(self):
        _text(self.session, "session")
        _guid(self.bus_guid)
        _unique(self.client)
        _unique(self.owner)
        _int(self.owner_epoch, "owner epoch")
        _int(self.notification_id, "notification ID", 1, UINT32_MAX)
        _int(self.generation, "slot generation")
        _int(self.episode, "episode")

    @property
    def wire_key(self):
        # Deliberately excludes service epoch and client: a daemon can
        # relinquish/reacquire the name, and delayed close signals have no
        # slot generation. The same ID is unsafe in that daemon on that bus.
        return self.bus_guid, self.owner, self.notification_id


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    identity: SlotIdentity
    status: SlotStatus

    def __post_init__(self):
        if type(self.identity) is not SlotIdentity or type(self.status) is not SlotStatus:
            raise ValueError("invalid ledger entry")


@dataclass(frozen=True, slots=True)
class SlotReservation:
    binding: BusBinding
    owner: str
    owner_epoch: int
    authority_generation: int
    claim: int
    episode: int

    def __post_init__(self):
        if type(self.binding) is not BusBinding:
            raise ValueError("invalid binding")
        _unique(self.owner)
        _int(self.owner_epoch, "owner epoch")
        _int(self.authority_generation, "authority generation")
        _int(self.claim, "reservation claim")
        _int(self.episode, "episode")


class IndependentStatus(str, Enum):
    PUBLISHED = "published"
    RETIRED = "retired"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class IndependentIdentity:
    binding: BusBinding
    owner: str
    owner_epoch: int
    notification_id: int
    origin: str
    sequence: int
    ordinal: int
    submitted_sequence: int
    status: IndependentStatus
    continuity_lost: bool = False

    def __post_init__(self):
        if type(self.binding) is not BusBinding:
            raise ValueError("invalid independent binding")
        _unique(self.owner)
        _int(self.owner_epoch, "owner epoch")
        _int(self.notification_id, "notification ID", 1, UINT32_MAX)
        _int(self.sequence, "request sequence")
        _int(self.ordinal, "request ordinal", 0)
        _int(self.submitted_sequence, "submission sequence")
        if (self.origin not in ("official", "manual") or type(self.status) is not IndependentStatus
                or type(self.continuity_lost) is not bool
                or (self.continuity_lost and self.status is not IndependentStatus.UNCERTAIN)):
            raise ValueError("invalid independent identity")

    @property
    def wire_key(self):
        return self.binding.guid, self.owner, self.notification_id


class NotificationOwnership:
    """Single-context Kp identity ledger, no external I/O or policy decisions.

    Only the owner context may mint tickets, bind connections or admit
    identities. A ticket is single-use and latest-wins. A newer observation
    invalidates an older in-flight lookup even if the newer observation is a
    communication failure. Future integration must mint signal tickets at
    ingress, not when deferred processing eventually occurs.

    An unresolved reservation is a fence, not proof of a sent notification.
    Only explicitly qualified NOT_SENT or EXPOSURE_RETIRED evidence can
    release it. C2 must independently reconcile wire results and signals.
    """

    def __init__(self, session: str):
        _text(session, "session")
        self._session = session
        self._owner_thread = get_ident()
        self._binding: BusBinding | None = None
        self._status = OwnerStatus.UNINITIALIZED
        self._last_confirmed_owner: str | None = None
        self._epoch = 0
        self._authority_generation = 0
        self._observation_sequence = 0
        self._pending_observation: ObservationTicket | None = None
        self._claim_sequence = 0
        self._slot_generation = 0
        self._ledger: dict[tuple[str, str, int], LedgerEntry] = {}
        self._independent: dict[tuple[str, str, int], IndependentIdentity] = {}
        self._active: SlotIdentity | None = None
        self._retiring: SlotIdentity | None = None
        self._unretired: SlotIdentity | None = None
        self._reservation: SlotReservation | None = None
        self._reservation_valid = False

    def _check_owner(self):
        if get_ident() != self._owner_thread:
            raise RuntimeError("notification ownership context required")

    @property
    def snapshot(self):
        self._check_owner()
        return OwnerSnapshot(
            self._binding, self._status,
            self._last_confirmed_owner if self._status is OwnerStatus.KNOWN else None,
            self._last_confirmed_owner, self._epoch, self._authority_generation,
        )

    @property
    def active(self):
        """Logical current slot, potentially suspended while owner is unknown."""
        self._check_owner()
        return self._active

    @property
    def retiring(self):
        """Re-arm revoked replacement authority; qualified close may remain."""
        self._check_owner()
        return self._retiring

    @property
    def unretired(self):
        """Known slot exposure; may be detached from current authority."""
        self._check_owner()
        return self._unretired

    @property
    def reservation(self):
        self._check_owner()
        return self._reservation

    @property
    def ledger_count(self):
        self._check_owner()
        return len(self._ledger) + len(self._independent)

    @property
    def capacity_exhausted(self):
        self._check_owner()
        return self.ledger_count >= LEDGER_CAPACITY

    def entry(self, slot: SlotIdentity):
        self._check_owner()
        if type(slot) is not SlotIdentity:
            raise ValueError("invalid slot")
        entry = self._ledger.get(slot.wire_key)
        return entry if entry is not None and entry.identity == slot else None

    def _invalidate_authority(self):
        self._authority_generation += 1
        # Keep the outstanding claim as a fence until exposure is resolved.
        self._reservation_valid = False

    def _detach_active(self):
        slot = self._active or self._retiring
        if slot is not None:
            self._ledger[slot.wire_key] = LedgerEntry(slot, SlotStatus.DETACHED)
            self._active = self._retiring = None
            # _unretired remains: owner loss is not popup retirement.

    def bind_bus(self, binding: BusBinding):
        """Admit qualified bus identity; never use a stale connection callback.

        The caller must obtain a genuine bus GUID and client unique name on
        the current connection. A generation is not itself proof of either.
        Rebinding the same bus/client suspends authority pending revalidation;
        changing bus or client detaches any active slot without retiring it.
        """
        self._check_owner()
        if type(binding) is not BusBinding or binding.session != self._session:
            raise ValueError("foreign or invalid bus binding")
        previous = self._binding
        if previous is not None and binding.generation <= previous.generation:
            return False
        self._binding = binding
        self._lose_independent_continuity()
        self._pending_observation = None
        self._invalidate_authority()
        if previous is not None:
            if (previous.guid, previous.client) != (binding.guid, binding.client):
                self._detach_active()
                self._last_confirmed_owner = None
            self._status = OwnerStatus.UNKNOWN
        return True

    def begin_observation(self, binding: BusBinding):
        """Return a ticket only for the current binding, superseding prior work."""
        self._check_owner()
        if type(binding) is not BusBinding or binding != self._binding:
            raise OwnershipError("observation requires current bus binding")
        self._observation_sequence += 1
        ticket = ObservationTicket(binding, self._observation_sequence)
        self._pending_observation = ticket
        return ticket

    def observe(self, ticket: ObservationTicket, evidence: OwnerEvidence):
        """Admit one current observation; false means stale/foreign/duplicate.

        KNOWN requires verified owner identity, ABSENT confirmed service
        absence, UNKNOWN any other failure. Neither absence nor replacement
        establishes that an existing popup is gone.
        """
        self._check_owner()
        if type(ticket) is not ObservationTicket or type(evidence) is not OwnerEvidence:
            raise ValueError("invalid observation")
        if (
            ticket != self._pending_observation
            or ticket.binding != self._binding
        ):
            return False
        self._pending_observation = None
        prior_status = self._status
        if (evidence.status is not OwnerStatus.KNOWN
                or evidence.owner != self._last_confirmed_owner
                or (prior_status is OwnerStatus.UNKNOWN and not evidence.continuity_confirmed)):
            self._lose_independent_continuity()
        if evidence.status is OwnerStatus.UNKNOWN:
            if prior_status is not OwnerStatus.UNKNOWN:
                self._invalidate_authority()
            self._status = OwnerStatus.UNKNOWN
        elif evidence.status is OwnerStatus.ABSENT:
            if prior_status is not OwnerStatus.ABSENT:
                self._invalidate_authority()
            self._detach_active()
            self._last_confirmed_owner = None
            self._status = OwnerStatus.ABSENT
        else:
            if evidence.owner != self._last_confirmed_owner:
                self._invalidate_authority()
                self._detach_active()
                self._epoch += 1
            elif prior_status is OwnerStatus.UNKNOWN and not evidence.continuity_confirmed:
                # Same unique name alone does not exclude an unobserved
                # release/reacquisition. Preserve the epoch history but do
                # not revive mutation authority without continuity evidence.
                self._invalidate_authority()
                self._detach_active()
            self._last_confirmed_owner = evidence.owner
            self._status = OwnerStatus.KNOWN
        return True

    def reserve_new(self, episode: int):
        """Reserve one Kp slot lifetime before the send; no ID adopted yet."""
        self._check_owner()
        _int(episode, "episode")
        if self._status is not OwnerStatus.KNOWN or self._binding is None:
            raise OwnershipError("owner not qualified")
        if self._unretired is not None or self._reservation is not None:
            raise OwnershipError("existing slot or reservation exposure unresolved")
        if self.capacity_exhausted:
            raise OwnershipError("identity ledger exhausted")
        self._claim_sequence += 1
        reservation = SlotReservation(
            self._binding, self._last_confirmed_owner, self._epoch,
            self._authority_generation, self._claim_sequence, episode,
        )
        self._reservation = reservation
        self._reservation_valid = True
        return reservation

    def reservation_current(self, reservation: SlotReservation):
        self._check_owner()
        return (
            type(reservation) is SlotReservation
            and reservation == self._reservation
            and self._reservation_valid
            and self._status is OwnerStatus.KNOWN
            and reservation.binding == self._binding
            and reservation.owner == self._last_confirmed_owner
            and reservation.owner_epoch == self._epoch
            and reservation.authority_generation == self._authority_generation
        )

    def invalidate_reservation(self, reservation: SlotReservation):
        """Fence a matching claim without asserting the external exposure ended."""
        self._check_owner()
        if type(reservation) is not SlotReservation or reservation != self._reservation:
            return False
        self._reservation_valid = False
        return True

    def resolve_reservation(self, reservation: SlotReservation, proof: ReservationResolution,
                            notification_id: int | None = None):
        """Release a claim only on caller-qualified no-send/retirement evidence.

        A created-and-closed ID, even if never adopted, must be tombstoned.
        If the ID collided with an already tracked identity, preserve the
        original entry; no additional ownership or cleanup authority is
        implied. A timeout, cancellation request, owner change or unknown
        returned ID is not sufficient evidence to release possible exposure.
        """
        self._check_owner()
        if type(proof) is not ReservationResolution:
            raise ValueError("qualified reservation resolution required")
        if type(reservation) is not SlotReservation or reservation != self._reservation:
            return False
        if proof is ReservationResolution.NOT_SENT:
            if notification_id is not None:
                raise ValueError("no-send resolution cannot assert an ID")
        else:
            _int(notification_id, "retired notification ID", 1, UINT32_MAX)
            key = reservation.binding.guid, reservation.owner, notification_id
            if key in self._independent:
                raise OwnershipError("reservation retirement collides with independent identity")
            if key not in self._ledger:
                if self.capacity_exhausted:
                    raise OwnershipError("cannot retain retired identity")
                slot = self._new_identity(reservation, notification_id)
                self._ledger[key] = LedgerEntry(slot, SlotStatus.RETIRED)
        self._reservation = None
        self._reservation_valid = False
        return True

    def _new_identity(self, reservation, notification_id):
        self._slot_generation += 1
        return SlotIdentity(
            self._session, reservation.binding.guid, reservation.binding.client,
            reservation.owner, reservation.owner_epoch, notification_id,
            self._slot_generation, reservation.episode,
        )

    def adopt_new(self, reservation: SlotReservation, notification_id: int):
        """Adopt a caller-qualified new ID once, after C2 reconciles wire evidence.

        Any failure on the matching reservation leaves it fenced. Reusing a
        retired or detached wire identity is forbidden even after owner gaps.
        """
        self._check_owner()
        if not self.reservation_current(reservation):
            raise OwnershipError("stale or invalid slot reservation")
        self._reservation_valid = False
        _int(notification_id, "notification ID", 1, UINT32_MAX)
        key = reservation.binding.guid, reservation.owner, notification_id
        if key in self._ledger or key in self._independent:
            raise OwnershipError("wire identity already tracked; unsafe reuse")
        if self.capacity_exhausted or self._unretired is not None:
            raise OwnershipError("slot admission no longer qualified")
        slot = self._new_identity(reservation, notification_id)
        self._ledger[key] = LedgerEntry(slot, SlotStatus.ACTIVE)
        self._active = self._unretired = slot
        self._reservation = None
        return slot

    def has_wire_history(self, bus_guid: str, owner: str, notification_id: int):
        """Read-only collision evidence; never a grant of ownership."""
        self._check_owner()
        _guid(bus_guid)
        _unique(owner)
        _int(notification_id, "notification ID", 1, UINT32_MAX)
        key = bus_guid, owner, notification_id
        return key in self._ledger or key in self._independent

    def can_close(self, slot: SlotIdentity):
        """True only for current qualified slot; remains available at capacity."""
        self._check_owner()
        return (
            type(slot) is SlotIdentity
            and (slot == self._active or slot == self._retiring)
            and self._status is OwnerStatus.KNOWN and self._binding is not None
            and slot.session == self._session and slot.bus_guid == self._binding.guid
            and slot.client == self._binding.client
            and slot.owner == self._last_confirmed_owner and slot.owner_epoch == self._epoch
        )

    def can_replace(self, slot: SlotIdentity, episode: int):
        self._check_owner()
        _int(episode, "episode")
        return self.can_close(slot) and slot == self._active and slot.episode == episode

    def qualify_replacement(self, slot: SlotIdentity, episode: int, returned_id: int):
        """Validate an already reconciled replacement; never allocate a generation."""
        self._check_owner()
        _int(returned_id, "returned ID", 1, UINT32_MAX)
        if not self.can_replace(slot, episode) or returned_id != slot.notification_id:
            raise OwnershipError("replacement identity not qualified")
        return slot

    def begin_retirement(self, slot: SlotIdentity):
        """Revoke replacement authority but keep an independently qualified close.

        This is a local re-arm/retirement transition, not a close request.
        C2 must validate the operation again immediately before sending.
        """
        self._check_owner()
        if type(slot) is not SlotIdentity or slot != self._active:
            return False
        self._active = None
        self._retiring = slot
        self._ledger[slot.wire_key] = LedgerEntry(slot, SlotStatus.RETIRING)
        self._invalidate_authority()
        return True

    def detach(self, slot: SlotIdentity):
        """Retire logical authority without claiming closure of the popup."""
        self._check_owner()
        if type(slot) is not SlotIdentity or slot not in (self._active, self._retiring):
            return False
        self._detach_active()
        self._invalidate_authority()
        return True

    def record_confirmed_retirement(self, slot: SlotIdentity):
        """Record caller-qualified closure of this exact slot lifetime.

        No raw NotificationClosed signal is accepted here. C2 must validate
        bus, owner, ID, generation, ordering and closure evidence first.
        This action remains available for detached slots and at ledger capacity.
        """
        self._check_owner()
        entry = self.entry(slot)
        if entry is None or entry.status is SlotStatus.RETIRED:
            return False
        self._ledger[slot.wire_key] = LedgerEntry(slot, SlotStatus.RETIRED)
        if self._active == slot:
            self._active = None
        if self._retiring == slot:
            self._retiring = None
        if self._unretired == slot:
            self._unretired = None
        self._invalidate_authority()
        return True

    def record_additional_retirement(self, source: SlotIdentity, notification_id: int):
        """Tombstone a separately qualified unexpected replacement identity.

        Caller must prove this ID was returned by a bound replacement and
        independently retired. No mutation authority is granted. The source
        must be the retained unretired slot; capacity and collisions fail closed.
        """
        self._check_owner()
        _int(notification_id, "notification ID", 1, UINT32_MAX)
        if (type(source) is not SlotIdentity or self._unretired != source
                or self.entry(source).status is not SlotStatus.DETACHED):
            raise OwnershipError("additional retirement requires detached retained source slot")
        key = source.bus_guid, source.owner, notification_id
        if key in self._ledger or key in self._independent or self.capacity_exhausted:
            raise OwnershipError("additional retired identity cannot be retained")
        self._slot_generation += 1
        slot = SlotIdentity(
            source.session, source.bus_guid, source.client, source.owner,
            source.owner_epoch, notification_id, self._slot_generation, source.episode,
        )
        self._ledger[key] = LedgerEntry(slot, SlotStatus.RETIRED)
        return slot

    def _lose_independent_continuity(self):
        # Bounded by the shared identity ledger, never remove history.
        for key, identity in self._independent.items():
            if identity.status is not IndependentStatus.RETIRED and not identity.continuity_lost:
                self._independent[key] = replace(
                    identity, status=IndependentStatus.UNCERTAIN, continuity_lost=True)

    def independent_entry(self, bus_guid, owner, notification_id):
        self._check_owner()
        _guid(bus_guid)
        _unique(owner)
        _int(notification_id, "notification ID", 1, UINT32_MAX)
        return self._independent.get((bus_guid, owner, notification_id))

    def record_independent(self, identity: IndependentIdentity):
        """Retain a bound independent result, never mint a Kp slot.

        Current ownership is required for PUBLISHED, while a stale bound
        result may be retained as UNCERTAIN. Caller qualifies wire provenance.
        """
        self._check_owner()
        if type(identity) is not IndependentIdentity or identity.binding.session != self._session:
            raise OwnershipError("foreign independent identity")
        if self.has_wire_history(*identity.wire_key):
            raise OwnershipError("independent identity collision")
        # Preserve the capacity reserved for a pending Kp claim.
        if self.ledger_count + int(self._reservation is not None) >= LEDGER_CAPACITY:
            raise OwnershipError("shared identity ledger exhausted")
        if identity.status is not IndependentStatus.UNCERTAIN and (
            identity.binding != self._binding or self._status is not OwnerStatus.KNOWN
            or identity.owner != self._last_confirmed_owner or identity.owner_epoch != self._epoch
        ):
            raise OwnershipError("independent identity not current")
        if (identity.binding != self._binding or self._status is not OwnerStatus.KNOWN
                or identity.owner != self._last_confirmed_owner or identity.owner_epoch != self._epoch):
            identity = replace(identity, status=IndependentStatus.UNCERTAIN, continuity_lost=True)
        self._independent[identity.wire_key] = identity
        return identity

    def retire_independent(self, identity: IndependentIdentity):
        """Record caller-qualified closure without changing Kp authority."""
        self._check_owner()
        if type(identity) is not IndependentIdentity:
            raise ValueError("invalid independent identity")
        if self._independent.get(identity.wire_key) != identity:
            return False
        if identity.status is IndependentStatus.RETIRED or identity.continuity_lost:
            return False
        if (identity.binding != self._binding or self._status is not OwnerStatus.KNOWN
                or identity.owner != self._last_confirmed_owner or identity.owner_epoch != self._epoch):
            return False
        self._independent[identity.wire_key] = replace(identity, status=IndependentStatus.RETIRED)
        return True

    def mark_independent_uncertain(self, identity: IndependentIdentity):
        self._check_owner()
        if (type(identity) is not IndependentIdentity
                or self._independent.get(identity.wire_key) != identity):
            return False
        self._independent[identity.wire_key] = replace(identity, status=IndependentStatus.UNCERTAIN)
        return True
