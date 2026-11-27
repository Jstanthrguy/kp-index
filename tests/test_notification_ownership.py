"""Offline KPA-04C1 qualification; no Gio, bus, persistence or alert policy."""
from space_weather_monitor.notification_ownership import IndependentIdentity, IndependentStatus
from dataclasses import FrozenInstanceError, replace
from threading import Thread
import unittest

from space_weather_monitor.notification_ownership import (
    BusBinding, LedgerEntry, NotificationOwnership, ObservationTicket,
    OwnerEvidence, OwnerStatus, OwnershipError, ReservationResolution,
    SlotStatus, LEDGER_CAPACITY,
)

GUID_A = "a" * 32
GUID_B = "b" * 32
OWNER_A = ":1.42"
OWNER_B = ":1.50"
CLIENT = ":1.100"


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.ledger = NotificationOwnership("session")
        self.bus = BusBinding("session", 1, GUID_A, CLIENT)
        self.assertTrue(self.ledger.bind_bus(self.bus))

    def observe(self, status, owner=None, continuity=False):
        ticket = self.ledger.begin_observation(self.bus)
        self.assertTrue(self.ledger.observe(ticket, OwnerEvidence(status, owner, continuity)))
        return self.ledger.snapshot

    def known(self, owner=OWNER_A, continuity=False):
        return self.observe(OwnerStatus.KNOWN, owner, continuity)

    def slot(self, ident=92, episode=1):
        if self.ledger.snapshot.status is not OwnerStatus.KNOWN:
            self.known()
        claim = self.ledger.reserve_new(episode)
        return self.ledger.adopt_new(claim, ident)

    def rebind(self, guid=GUID_A, client=CLIENT):
        self.bus = BusBinding("session", self.bus.generation + 1, guid, client)
        self.assertTrue(self.ledger.bind_bus(self.bus))

    def test_immutable_identity_and_validated_payloads(self):
        slot = self.slot()
        entry = self.ledger.entry(slot)
        for obj, field, value in (
            (self.bus, "guid", GUID_B),
            (slot, "notification_id", 93),
            (entry, "status", SlotStatus.RETIRED),
            (self.ledger.snapshot, "epoch", 99),
        ):
            with self.subTest(field=field), self.assertRaises(FrozenInstanceError):
                setattr(obj, field, value)
        for mutation in (
            lambda: replace(slot, notification_id=True),
            lambda: replace(slot, owner="org.freedesktop.Notifications"),
            lambda: replace(self.bus, guid=["mutable"]),
            lambda: OwnerEvidence(OwnerStatus.UNKNOWN, OWNER_A),
            lambda: OwnerEvidence(OwnerStatus.ABSENT, continuity_confirmed=True),
            lambda: OwnerEvidence(OwnerStatus.KNOWN, ":invalid"),
            lambda: LedgerEntry(slot, "active"),
        ):
            with self.assertRaises(ValueError):
                mutation()

    def test_initial_binding_requires_verified_owner(self):
        self.assertEqual(OwnerStatus.UNINITIALIZED, self.ledger.snapshot.status)
        self.assertEqual(0, self.ledger.snapshot.epoch)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(1)
        snap = self.known()
        self.assertEqual(1, snap.epoch)
        self.assertEqual(OWNER_A, snap.owner)

    def test_same_owner_revalidation_preserves_epoch_and_slot(self):
        slot = self.slot()
        before = self.ledger.snapshot
        self.assertEqual(before, self.known())
        self.assertTrue(self.ledger.can_replace(slot, 1))
        self.assertEqual(slot, self.ledger.active)

    def test_unknown_preserves_history_but_suspends_mutation(self):
        slot = self.slot()
        before = self.ledger.snapshot
        snap = self.observe(OwnerStatus.UNKNOWN)
        self.assertEqual(before.epoch, snap.epoch)
        self.assertEqual(OWNER_A, snap.last_confirmed_owner)
        self.assertIsNone(snap.owner)
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(SlotStatus.ACTIVE, self.ledger.entry(slot).status)
        self.assertFalse(self.ledger.can_replace(slot, 1))
        self.assertFalse(self.ledger.can_close(slot))
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)

    def test_same_owner_after_unknown_requires_continuity(self):
        slot = self.slot()
        self.observe(OwnerStatus.UNKNOWN)
        snap = self.known()
        self.assertEqual(slot.owner_epoch, snap.epoch)
        self.assertIsNone(self.ledger.active)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)
        self.assertFalse(self.ledger.can_close(slot))
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)

    def test_qualified_continuity_restores_same_owner_mutation(self):
        slot = self.slot()
        self.observe(OwnerStatus.UNKNOWN)
        snap = self.known(continuity=True)
        self.assertEqual(slot.owner_epoch, snap.epoch)
        self.assertEqual(slot, self.ledger.active)
        self.assertTrue(self.ledger.can_close(slot))

    def test_confirmed_absence_detaches_without_retirement(self):
        slot = self.slot()
        snap = self.observe(OwnerStatus.ABSENT)
        self.assertIsNone(snap.owner)
        self.assertIsNone(snap.last_confirmed_owner)
        self.assertIsNone(self.ledger.active)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)
        self.assertFalse(self.ledger.can_close(slot))
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)

    def test_reacquisition_after_confirmed_gap_advances_epoch(self):
        slot = self.slot()
        self.observe(OwnerStatus.ABSENT)
        self.observe(OwnerStatus.UNKNOWN)
        snap = self.known(continuity=True)
        self.assertEqual(slot.owner_epoch + 1, snap.epoch)
        self.assertFalse(self.ledger.can_close(slot))
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)

    def test_confirmed_replacement_does_not_assert_popup_retirement(self):
        slot = self.slot()
        snap = self.known(OWNER_B)
        self.assertEqual(slot.owner_epoch + 1, snap.epoch)
        self.assertEqual(OWNER_B, snap.owner)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        self.assertTrue(self.ledger.record_confirmed_retirement(slot))
        new_slot = self.slot(92, 2)
        self.assertEqual(OWNER_B, new_slot.owner)
        self.assertNotEqual(slot.wire_key, new_slot.wire_key)

    def test_stale_observation_and_duplicate_rejected(self):
        earlier = self.ledger.begin_observation(self.bus)
        later = self.ledger.begin_observation(self.bus)
        self.assertTrue(self.ledger.observe(later, OwnerEvidence(OwnerStatus.KNOWN, OWNER_B)))
        snapshot = self.ledger.snapshot
        self.assertFalse(self.ledger.observe(earlier, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A)))
        self.assertFalse(self.ledger.observe(later, OwnerEvidence(OwnerStatus.ABSENT)))
        self.assertEqual(snapshot, self.ledger.snapshot)

    def test_newer_failure_supersedes_old_success(self):
        older = self.ledger.begin_observation(self.bus)
        newer = self.ledger.begin_observation(self.bus)
        self.assertTrue(self.ledger.observe(newer, OwnerEvidence(OwnerStatus.UNKNOWN)))
        self.assertFalse(self.ledger.observe(older, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A)))
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)

    def test_foreign_ticket_and_stale_binding_rejected(self):
        ticket = self.ledger.begin_observation(self.bus)
        foreign = ObservationTicket(BusBinding("foreign", 1, GUID_A, CLIENT), ticket.sequence)
        self.assertFalse(self.ledger.observe(foreign, OwnerEvidence(OwnerStatus.ABSENT)))
        old_bus = self.bus
        self.rebind()
        self.assertFalse(self.ledger.bind_bus(old_bus))
        self.assertFalse(self.ledger.observe(ticket, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A)))
        with self.assertRaises(OwnershipError):
            self.ledger.begin_observation(old_bus)
        with self.assertRaises(ValueError):
            self.ledger.bind_bus(BusBinding("foreign", 9, GUID_A, CLIENT))

    def test_same_bus_client_rebind_requires_revalidation(self):
        slot = self.slot()
        self.rebind()
        self.assertFalse(self.ledger.can_close(slot))
        self.known(continuity=True)
        self.assertTrue(self.ledger.can_close(slot))
        self.assertEqual(slot.owner_epoch, self.ledger.snapshot.epoch)

    def test_changed_bus_fences_old_slot_and_isolates_wire_identity(self):
        slot = self.slot()
        self.rebind(GUID_B)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)
        self.known()
        self.assertEqual(slot.owner_epoch + 1, self.ledger.snapshot.epoch)
        self.assertFalse(self.ledger.can_close(slot))
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        self.ledger.record_confirmed_retirement(slot)
        new = self.slot(92, 2)
        self.assertEqual(GUID_B, new.bus_guid)
        self.assertNotEqual(slot.wire_key, new.wire_key)
        self.assertFalse(self.ledger.record_confirmed_retirement(slot))
        self.assertEqual(new, self.ledger.active)

    def test_changed_client_on_same_bus_detaches_and_keeps_wire_history(self):
        slot = self.slot()
        self.rebind(client=":1.101")
        self.known()
        self.assertFalse(self.ledger.can_close(slot))
        self.ledger.record_confirmed_retirement(slot)
        claim = self.ledger.reserve_new(2)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, slot.notification_id)
        self.assertTrue(self.ledger.has_wire_history(GUID_A, OWNER_A, 92))

    def test_only_one_authoritative_slot_and_reservation(self):
        self.known()
        claim = self.ledger.reserve_new(1)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        slot = self.ledger.adopt_new(claim, 92)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 93)
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(1, self.ledger.ledger_count)

    def test_same_owner_revalidation_does_not_invalidate_current_reservation(self):
        self.known()
        claim = self.ledger.reserve_new(1)
        self.known()
        self.assertTrue(self.ledger.reservation_current(claim))
        self.assertEqual(92, self.ledger.adopt_new(claim, 92).notification_id)

    def test_replacement_keeps_generation_and_refuses_wrong_episode_or_id(self):
        slot = self.slot()
        for _ in range(3):
            self.assertEqual(slot, self.ledger.qualify_replacement(slot, 1, 92))
        self.assertEqual(1, slot.generation)
        self.assertEqual(1, self.ledger.ledger_count)
        with self.assertRaises(OwnershipError):
            self.ledger.qualify_replacement(slot, 2, 92)
        with self.assertRaises(OwnershipError):
            self.ledger.qualify_replacement(slot, 1, 93)
        self.ledger.record_confirmed_retirement(slot)
        self.assertEqual(2, self.slot(93, 2).generation)

    def test_rearm_revokes_replace_but_keeps_qualified_close(self):
        slot = self.slot()
        self.assertTrue(self.ledger.begin_retirement(slot))
        self.assertFalse(self.ledger.begin_retirement(slot))
        self.assertIsNone(self.ledger.active)
        self.assertEqual(slot, self.ledger.retiring)
        self.assertEqual(SlotStatus.RETIRING, self.ledger.entry(slot).status)
        self.assertFalse(self.ledger.can_replace(slot, 1))
        self.assertTrue(self.ledger.can_close(slot))
        with self.assertRaises(OwnershipError):
            self.ledger.qualify_replacement(slot, 1, 92)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        self.assertTrue(self.ledger.record_confirmed_retirement(slot))
        self.assertIsNone(self.ledger.retiring)
        self.assertIsNone(self.ledger.unretired)

    def test_owner_handover_fences_retiring_slot_without_retirement(self):
        slot = self.slot()
        self.ledger.begin_retirement(slot)
        self.known(OWNER_B)
        self.assertIsNone(self.ledger.retiring)
        self.assertFalse(self.ledger.can_close(slot))
        self.assertEqual(slot, self.ledger.unretired)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)

    def test_unknown_suspends_retiring_close_and_unproven_gap_detaches(self):
        slot = self.slot()
        self.ledger.begin_retirement(slot)
        self.observe(OwnerStatus.UNKNOWN)
        self.assertFalse(self.ledger.can_close(slot))
        self.known(continuity=True)
        self.assertTrue(self.ledger.can_close(slot))
        self.assertFalse(self.ledger.can_replace(slot, 1))
        self.observe(OwnerStatus.UNKNOWN)
        self.known()
        self.assertFalse(self.ledger.can_close(slot))
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)

    def test_explicit_detachment_is_not_retirement(self):
        slot = self.slot()
        self.assertTrue(self.ledger.detach(slot))
        self.assertFalse(self.ledger.detach(slot))
        self.assertFalse(self.ledger.can_replace(slot, 1))
        self.assertEqual(slot, self.ledger.unretired)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        self.assertTrue(self.ledger.record_confirmed_retirement(slot))
        self.assertIsNone(self.ledger.unretired)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)

    def test_retired_id_cannot_recycle_in_same_epoch(self):
        slot = self.slot()
        self.ledger.record_confirmed_retirement(slot)
        claim = self.ledger.reserve_new(2)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 92)
        self.assertFalse(self.ledger.reservation_current(claim))
        self.assertEqual(claim, self.ledger.reservation)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 93)

    def test_retired_id_survives_absence_and_reacquisition(self):
        slot = self.slot()
        self.ledger.record_confirmed_retirement(slot)
        self.observe(OwnerStatus.ABSENT)
        self.known()
        claim = self.ledger.reserve_new(2)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 92)
        self.assertEqual(1, self.ledger.ledger_count)

    def test_retired_id_survives_different_owner_then_original_owner(self):
        slot = self.slot()
        self.ledger.record_confirmed_retirement(slot)
        self.known(OWNER_B)
        other = self.slot(92, 2)
        self.ledger.record_confirmed_retirement(other)
        self.known(OWNER_A)
        claim = self.ledger.reserve_new(3)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 92)
        self.assertEqual(2, self.ledger.ledger_count)

    def test_unknown_invalidates_claim_even_if_continuity_later_qualified(self):
        self.known()
        claim = self.ledger.reserve_new(1)
        self.observe(OwnerStatus.UNKNOWN)
        self.known(continuity=True)
        self.assertFalse(self.ledger.reservation_current(claim))
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 92)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        self.assertTrue(self.ledger.resolve_reservation(claim, ReservationResolution.NOT_SENT))
        new_claim = self.ledger.reserve_new(2)
        self.assertNotEqual(claim.claim, new_claim.claim)

    def test_invalidated_reservation_requires_explicit_resolution(self):
        self.known()
        claim = self.ledger.reserve_new(1)
        self.assertTrue(self.ledger.invalidate_reservation(claim))
        self.assertFalse(self.ledger.reservation_current(claim))
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(2)
        with self.assertRaises(ValueError):
            self.ledger.resolve_reservation(claim, "timeout")
        with self.assertRaises(ValueError):
            self.ledger.resolve_reservation(claim, ReservationResolution.EXPOSURE_RETIRED)
        with self.assertRaises(ValueError):
            self.ledger.resolve_reservation(claim, ReservationResolution.NOT_SENT, 92)
        self.assertEqual(claim, self.ledger.reservation)

    def test_created_then_closed_before_adoption_is_tombstoned(self):
        self.known()
        claim = self.ledger.reserve_new(1)
        self.ledger.invalidate_reservation(claim)
        self.assertTrue(self.ledger.resolve_reservation(
            claim, ReservationResolution.EXPOSURE_RETIRED, 92))
        self.assertIsNone(self.ledger.active)
        self.assertTrue(self.ledger.has_wire_history(GUID_A, OWNER_A, 92))
        self.assertEqual(1, self.ledger.ledger_count)
        new = self.ledger.reserve_new(2)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(new, 92)

    def test_recycled_exposure_resolution_preserves_original_entry(self):
        slot = self.slot()
        self.ledger.record_confirmed_retirement(slot)
        before = self.ledger.entry(slot)
        claim = self.ledger.reserve_new(2)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 92)
        self.assertTrue(self.ledger.resolve_reservation(
            claim, ReservationResolution.EXPOSURE_RETIRED, 92))
        self.assertEqual(before, self.ledger.entry(slot))
        self.assertEqual(1, self.ledger.ledger_count)

    def test_stale_reservation_resolution_cannot_release_new_claim(self):
        self.known()
        old = self.ledger.reserve_new(1)
        self.ledger.resolve_reservation(old, ReservationResolution.NOT_SENT)
        current = self.ledger.reserve_new(2)
        self.assertFalse(self.ledger.resolve_reservation(old, ReservationResolution.NOT_SENT))
        self.assertFalse(self.ledger.invalidate_reservation(old))
        self.assertTrue(self.ledger.reservation_current(current))

    def test_forged_slot_generation_cannot_replace_close_or_retire(self):
        slot = self.slot()
        for forged in (
            replace(slot, generation=slot.generation + 1),
            replace(slot, session="foreign"),
            replace(slot, owner_epoch=slot.owner_epoch + 1),
            replace(slot, bus_guid=GUID_B),
            replace(slot, episode=2),
        ):
            self.assertFalse(self.ledger.can_close(forged))
            self.assertFalse(self.ledger.can_replace(forged, forged.episode))
            self.assertFalse(self.ledger.record_confirmed_retirement(forged))
            self.assertFalse(self.ledger.detach(forged))
        self.assertEqual(slot, self.ledger.active)

    def test_invalid_returned_id_fences_reservation(self):
        self.known()
        claim = self.ledger.reserve_new(1)
        with self.assertRaises(ValueError):
            self.ledger.adopt_new(claim, True)
        self.assertEqual(claim, self.ledger.reservation)
        self.assertFalse(self.ledger.reservation_current(claim))
        self.assertEqual(0, self.ledger.ledger_count)

    def test_full_capacity_retains_all_history_and_allows_qualified_retirement(self):
        self.known()
        first = None
        for ident in range(1, LEDGER_CAPACITY + 1):
            slot = self.slot(ident, ident)
            if first is None:
                first = slot
            if ident != LEDGER_CAPACITY:
                self.assertTrue(self.ledger.record_confirmed_retirement(slot))
        self.assertTrue(self.ledger.capacity_exhausted)
        self.assertEqual(LEDGER_CAPACITY, self.ledger.ledger_count)
        self.assertTrue(self.ledger.can_close(slot))
        self.assertTrue(self.ledger.can_replace(slot, LEDGER_CAPACITY))
        self.assertTrue(self.ledger.begin_retirement(slot))
        self.assertTrue(self.ledger.can_close(slot))
        self.assertFalse(self.ledger.can_replace(slot, LEDGER_CAPACITY))
        self.assertTrue(self.ledger.record_confirmed_retirement(slot))
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(first).status)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(LEDGER_CAPACITY + 1)
        self.observe(OwnerStatus.ABSENT)
        self.known(OWNER_B)
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(LEDGER_CAPACITY + 1)
        self.rebind(GUID_B)
        self.known()
        with self.assertRaises(OwnershipError):
            self.ledger.reserve_new(LEDGER_CAPACITY + 1)
        self.assertEqual(LEDGER_CAPACITY, self.ledger.ledger_count)

    def test_last_reserved_capacity_can_tombstone_unadopted_id(self):
        self.known()
        for ident in range(1, LEDGER_CAPACITY):
            slot = self.slot(ident)
            self.ledger.record_confirmed_retirement(slot)
        claim = self.ledger.reserve_new(1)
        self.ledger.invalidate_reservation(claim)
        self.assertTrue(self.ledger.resolve_reservation(
            claim, ReservationResolution.EXPOSURE_RETIRED, LEDGER_CAPACITY))
        self.assertTrue(self.ledger.capacity_exhausted)
        self.assertTrue(self.ledger.has_wire_history(GUID_A, OWNER_A, LEDGER_CAPACITY))

    def test_additional_retirement_does_not_revive_or_remove_source(self):
        slot = self.slot()
        self.ledger.detach(slot)
        extra = self.ledger.record_additional_retirement(slot, 101)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(extra).status)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertIsNone(self.ledger.active)
        with self.assertRaises(OwnershipError):
            self.ledger.record_additional_retirement(slot, 101)
        with self.assertRaises(OwnershipError):
            self.ledger.record_additional_retirement(slot, 92)
        self.ledger.record_confirmed_retirement(slot)
        with self.assertRaises(OwnershipError):
            self.ledger.record_additional_retirement(slot, 102)

    def test_additional_retirement_fails_closed_at_capacity(self):
        self.known()
        for ident in range(1, LEDGER_CAPACITY + 1):
            slot = self.slot(ident)
            if ident != LEDGER_CAPACITY:
                self.ledger.record_confirmed_retirement(slot)
        self.ledger.detach(slot)
        with self.assertRaises(OwnershipError):
            self.ledger.record_additional_retirement(slot, LEDGER_CAPACITY + 1)
        self.assertEqual(LEDGER_CAPACITY, self.ledger.ledger_count)
        self.assertTrue(self.ledger.record_confirmed_retirement(slot))

    def independent(self, ident, status=IndependentStatus.PUBLISHED):
        snap = self.ledger.snapshot
        return IndependentIdentity(snap.binding, snap.owner, snap.epoch, ident,
                                   "official", ident, 0, 1, status)

    def test_independent_ledger_does_not_change_slot_authority(self):
        slot = self.slot(92)
        snap = self.ledger.snapshot
        identity = self.ledger.record_independent(self.independent(101))
        self.assertEqual(snap, self.ledger.snapshot)
        self.assertEqual(slot, self.ledger.active)
        self.assertTrue(self.ledger.retire_independent(identity))
        self.assertFalse(self.ledger.retire_independent(identity))
        self.assertEqual(snap, self.ledger.snapshot)
        self.assertEqual(2, self.ledger.ledger_count)

    def test_cross_origin_collision_rejects_adoption_and_tombstone(self):
        self.known()
        entry = self.ledger.record_independent(self.independent(92))
        self.assertTrue(self.ledger.retire_independent(entry))
        claim = self.ledger.reserve_new(1)
        with self.assertRaises(OwnershipError):
            self.ledger.adopt_new(claim, 92)
        with self.assertRaises(OwnershipError):
            self.ledger.resolve_reservation(claim, ReservationResolution.EXPOSURE_RETIRED, 92)
        self.assertEqual(claim, self.ledger.reservation)

    def test_independent_cannot_claim_kp_identity(self):
        slot = self.slot(92)
        with self.assertRaises(OwnershipError):
            self.ledger.record_independent(self.independent(92))
        self.ledger.record_confirmed_retirement(slot)
        with self.assertRaises(OwnershipError):
            self.ledger.record_independent(self.independent(92))

    def test_combined_capacity_preserves_reserved_kp_position(self):
        self.known()
        for ident in range(1, LEDGER_CAPACITY):
            self.ledger.record_independent(self.independent(ident))
        claim = self.ledger.reserve_new(1)
        with self.assertRaises(OwnershipError):
            self.ledger.record_independent(self.independent(LEDGER_CAPACITY))
        slot = self.ledger.adopt_new(claim, LEDGER_CAPACITY)
        self.assertEqual(LEDGER_CAPACITY, self.ledger.ledger_count)
        self.assertTrue(self.ledger.capacity_exhausted)
        self.assertTrue(self.ledger.record_confirmed_retirement(slot))

    def test_independent_owner_gap_retains_history_without_retirement_authority(self):
        self.known()
        original = self.ledger.record_independent(self.independent(92))
        snap = self.ledger.snapshot
        self.ledger.observe(self.ledger.begin_observation(snap.binding), OwnerEvidence(OwnerStatus.UNKNOWN))
        self.ledger.observe(self.ledger.begin_observation(snap.binding), OwnerEvidence(OwnerStatus.KNOWN, snap.owner))
        current = self.ledger.independent_entry(snap.binding.guid, snap.owner, 92)
        self.assertTrue(current.continuity_lost)
        self.assertEqual(IndependentStatus.UNCERTAIN, current.status)
        self.assertFalse(self.ledger.retire_independent(original))
        self.assertFalse(self.ledger.retire_independent(current))
        self.assertTrue(self.ledger.has_wire_history(*original.wire_key))

    def test_single_owner_context(self):
        self.known()
        slot = self.slot()
        rejected = []
        def other():
            for fn in (
                lambda: self.ledger.snapshot,
                lambda: self.ledger.begin_observation(self.bus),
                lambda: self.ledger.bind_bus(self.bus),
                lambda: self.ledger.reserve_new(2),
                lambda: self.ledger.record_confirmed_retirement(slot),
            ):
                try:
                    fn()
                except RuntimeError:
                    rejected.append(True)
        t = Thread(target=other)
        t.start()
        t.join(1)
        self.assertEqual([True] * 5, rejected)
        self.assertEqual(slot, self.ledger.active)


if __name__ == "__main__":
    unittest.main()
