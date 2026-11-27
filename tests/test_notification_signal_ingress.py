"""KPA-04C2A offline signal ingress and ordering qualification."""
from dataclasses import FrozenInstanceError, replace
from threading import Thread
import unittest

from space_weather_monitor.notification_ownership import (
    BusBinding, NotificationOwnership, OwnerEvidence, OwnerStatus, SlotStatus,
)
from space_weather_monitor.notification_signal_ingress import (
    CloseEvidence, IngressError, IngressFault, LookupResult, NotificationSignalIngress,
    OwnerChange, SignalKind, SubscriptionRetirement,
)
from space_weather_monitor.notification_transport import DBUS_PATH, DBUS_SERVICE, INTERFACE, PATH, SERVICE


GUID_A = "a" * 32
GUID_B = "b" * 32
CLIENT = ":1.100"
OWNER_A = ":1.42"
OWNER_B = ":1.50"


class FakeConnection:
    def __init__(self, guid=GUID_A, client=CLIENT):
        self.guid = guid
        self.client = client
        self.closed = False

    def get_guid(self):
        return self.guid

    def get_unique_name(self):
        return self.client

    def is_closed(self):
        return self.closed


class Variant:
    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def get_type_string(self):
        return self.signature

    def unpack(self):
        return self.value


class BrokenVariant:
    def get_type_string(self):
        raise RuntimeError("invalid data")


class IngressTests(unittest.TestCase):
    def setUp(self):
        self.ledger = NotificationOwnership("session")
        self.ingress = NotificationSignalIngress(self.ledger)
        self.connection = FakeConnection()
        self.binding = BusBinding("session", 1, GUID_A, CLIENT)
        self.owner, self.close = self.ingress.attach(self.binding, self.connection)

    def register(self):
        self.assertTrue(self.ingress.register_local(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.register_local(self.close, self.connection, 18))
        self.assertTrue(self.ingress.begin_match(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.begin_match(self.close, self.connection, 18))

    def ready(self):
        self.register()
        self.assertTrue(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.confirm_match(self.close, self.connection, 18))

    def lookup(self, status=OwnerStatus.KNOWN, owner=OWNER_A, continuity=False):
        ticket = self.ingress.begin_lookup(self.binding, self.connection)
        return self.ingress.complete_lookup(ticket, self.connection,
                                           OwnerEvidence(status, owner, continuity))

    def qualified(self):
        self.ready()
        self.lookup()

    def owner_signal(self, old=OWNER_A, new=OWNER_B, **kwargs):
        values = dict(ticket=self.owner, connection=self.connection, sender=DBUS_SERVICE,
                      path=DBUS_PATH, interface=DBUS_SERVICE, member="NameOwnerChanged",
                      parameters=Variant("(sss)", (SERVICE, old, new)))
        values.update(kwargs)
        return self.ingress.owner_changed(**values)

    def close_signal(self, ident=92, reason=2, **kwargs):
        values = dict(ticket=self.close, connection=self.connection, sender=OWNER_A,
                      path=PATH, interface=INTERFACE, member="NotificationClosed",
                      parameters=Variant("(uu)", (ident, reason)))
        values.update(kwargs)
        return self.ingress.notification_closed(**values)

    def slot(self):
        claim = self.ledger.reserve_new(1)
        return self.ledger.adopt_new(claim, 92)

    def test_binding_is_not_subscription_readiness(self):
        self.assertFalse(self.ingress.subscriptions_ready)
        self.assertFalse(self.ingress.mutation_ready)
        with self.assertRaises(IngressError):
            self.ingress.begin_lookup(self.binding, self.connection)

    def test_local_registration_is_not_match_readiness(self):
        self.register()
        self.assertFalse(self.ingress.subscriptions_ready)
        self.assertFalse(self.ingress.confirm_match(self.owner, self.connection, 18))
        self.assertTrue(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.subscriptions_ready)
        self.assertTrue(self.ingress.confirm_match(self.close, self.connection, 18))
        self.assertTrue(self.ingress.subscriptions_ready)
        self.assertFalse(self.ingress.mutation_ready)
        result = self.lookup()
        self.assertIsInstance(result, LookupResult)
        self.assertTrue(self.ingress.mutation_ready)

    def test_match_confirmation_before_local_registration_rejected(self):
        self.assertFalse(self.ingress.begin_match(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.subscriptions_ready)

    def test_match_confirmation_requires_reserved_attempt(self):
        self.assertTrue(self.ingress.register_local(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.begin_match(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.begin_match(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.begin_match(self.owner, self.connection, 17))

    def test_retirement_preserves_unresolved_match_obligation(self):
        self.register()
        self.assertTrue(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.fail_subscription(self.close, self.connection))
        retired = self.ingress.retire(self.binding, self.connection)
        self.assertEqual((SignalKind.OWNER,), retired.confirmed_matches)
        self.assertEqual((SignalKind.CLOSE,), retired.unresolved_matches)
        self.assertEqual((17, 18), retired.local_handles)
        self.assertFalse(self.ingress.confirm_match(self.close, self.connection, 18))
        self.assertFalse(self.ingress.subscriptions_ready)

    def test_duplicate_registration_and_match_ack_contained(self):
        self.ready()
        self.assertFalse(self.ingress.register_local(self.owner, self.connection, 19))
        self.assertFalse(self.ingress.register_local(self.close, self.connection, 17))
        self.assertFalse(self.ingress.confirm_match(self.owner, self.connection, 17))
        self.assertTrue(self.ingress.subscriptions_ready)

    def test_handle_cannot_be_shared_between_subscriptions(self):
        self.assertTrue(self.ingress.register_local(self.owner, self.connection, 17))
        self.assertFalse(self.ingress.register_local(self.close, self.connection, 17))
        self.assertFalse(self.ingress.subscriptions_ready)

    def test_connection_object_identity_required_even_if_guid_and_client_match(self):
        self.qualified()
        other = FakeConnection()
        snapshot = self.ledger.snapshot
        self.assertIsNone(self.owner_signal(connection=other))
        self.assertIsNone(self.close_signal(connection=other))
        self.assertEqual(snapshot, self.ledger.snapshot)
        with self.assertRaises(IngressError):
            self.ingress.begin_lookup(self.binding, other)

    def test_wrong_connection_guid_or_client_rejects_attach(self):
        other = NotificationSignalIngress(NotificationOwnership("session"))
        for conn in (FakeConnection(GUID_B), FakeConnection(client=":1.101")):
            with self.assertRaises(IngressError):
                other.attach(self.binding, conn)

    def test_binding_generation_retirement_rejects_old_callback(self):
        self.qualified()
        old_owner, old_close, old_binding = self.owner, self.close, self.binding
        retired = self.ingress.retire(self.binding, self.connection)
        self.assertEqual((17, 18), retired.local_handles)
        self.assertEqual((SignalKind.OWNER, SignalKind.CLOSE), retired.confirmed_matches)
        self.binding = replace(self.binding, generation=2)
        self.owner, self.close = self.ingress.attach(self.binding, self.connection)
        self.qualified()
        snapshot = self.ledger.snapshot
        self.assertIsNone(self.owner_signal(ticket=old_owner))
        self.assertIsNone(self.close_signal(ticket=old_close))
        self.assertIsNone(self.ingress.retire(old_binding, self.connection))
        self.assertFalse(self.ingress.confirm_match(old_owner, self.connection, 17))
        self.assertEqual(snapshot, self.ledger.snapshot)

    def test_attach_requires_previous_retirement(self):
        with self.assertRaises(IngressError):
            self.ingress.attach(replace(self.binding, generation=2), self.connection)
        self.ingress.retire(self.binding, self.connection)
        with self.assertRaises(IngressError):
            self.ingress.attach(self.binding, self.connection)

    def test_closed_connection_fences_and_can_be_retired(self):
        self.qualified()
        slot = self.slot()
        self.connection.closed = True
        self.assertFalse(self.ingress.mutation_ready)
        self.assertIsNone(self.close_signal())
        retired = self.ingress.retire(self.binding, self.connection)
        self.assertIsInstance(retired, SubscriptionRetirement)
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertFalse(self.ledger.can_close(slot))
        self.assertFalse(self.ingress.subscriptions_ready)
        self.assertIsNone(self.ingress.retire(self.binding, self.connection))

    def test_subscription_failure_revokes_ready_and_pending_lookup(self):
        self.qualified()
        ticket = self.ingress.begin_lookup(self.binding, self.connection)
        self.assertTrue(self.ingress.fail_subscription(self.close, self.connection))
        self.assertFalse(self.ingress.subscriptions_ready)
        self.assertFalse(self.ingress.mutation_ready)
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.assertIsNone(self.ingress.complete_lookup(
            ticket, self.connection, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A)))
        self.assertFalse(self.ingress.confirm_match(self.close, self.connection, 18))

    def test_newer_lookup_supersedes_old_and_duplicate_completion(self):
        self.ready()
        older = self.ingress.begin_lookup(self.binding, self.connection)
        newer = self.ingress.begin_lookup(self.binding, self.connection)
        self.assertGreater(newer.sequence, older.sequence)
        self.assertIsNone(self.ingress.complete_lookup(
            older, self.connection, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A)))
        result = self.ingress.complete_lookup(
            newer, self.connection, OwnerEvidence(OwnerStatus.KNOWN, OWNER_B))
        self.assertGreater(result.sequence, newer.sequence)
        self.assertIsNone(self.ingress.complete_lookup(
            newer, self.connection, OwnerEvidence(OwnerStatus.ABSENT)))
        self.assertEqual(OWNER_B, self.ledger.snapshot.owner)

    def test_authenticated_signal_supersedes_earlier_lookup(self):
        self.qualified()
        slot = self.slot()
        older = self.ingress.begin_lookup(self.binding, self.connection)
        change = self.owner_signal()
        self.assertIsInstance(change, OwnerChange)
        self.assertTrue(change.chain_consistent)
        self.assertGreater(change.sequence, older.sequence)
        self.assertEqual(OWNER_B, self.ledger.snapshot.owner)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)
        self.assertIsNone(self.ingress.complete_lookup(
            older, self.connection, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A)))
        self.assertFalse(self.ingress.mutation_ready)
        self.lookup(owner=OWNER_B)
        self.assertTrue(self.ingress.mutation_ready)

    def test_signal_during_setup_requires_fresh_baseline(self):
        self.register()
        change = self.owner_signal(old="", new=OWNER_A)
        self.assertFalse(change.chain_consistent)
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.ingress.confirm_match(self.owner, self.connection, 17)
        self.ingress.confirm_match(self.close, self.connection, 18)
        self.assertFalse(self.ingress.mutation_ready)
        self.lookup()
        self.assertTrue(self.ingress.mutation_ready)

    def test_confirmed_owner_loss_and_reacquisition(self):
        self.qualified()
        slot = self.slot()
        loss = self.owner_signal(new="")
        self.assertTrue(loss.chain_consistent)
        self.assertEqual(OwnerStatus.ABSENT, self.ledger.snapshot.status)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertFalse(self.ingress.mutation_ready)
        acquire = self.owner_signal(old="", new=OWNER_A)
        self.assertTrue(acquire.chain_consistent)
        self.assertEqual(slot.owner_epoch + 1, self.ledger.snapshot.epoch)
        self.assertFalse(self.ledger.can_close(slot))
        self.assertFalse(self.ingress.mutation_ready)

    def test_contradictory_or_duplicate_owner_signal_fails_closed(self):
        self.qualified()
        self.owner_signal()
        self.lookup(owner=OWNER_B)
        duplicate = self.owner_signal()
        self.assertFalse(duplicate.chain_consistent)
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.assertFalse(self.ingress.mutation_ready)
        self.lookup(owner=OWNER_B)
        self.assertTrue(self.ingress.mutation_ready)

    def test_foreign_owner_sender_path_interface_member_and_name_are_ignored(self):
        self.qualified()
        snapshot = self.ledger.snapshot
        seq = self.ingress.sequence
        for kwargs in (
            {"sender": ":1.0"}, {"sender": OWNER_A}, {"path": PATH},
            {"interface": INTERFACE}, {"member": "Other"},
            {"parameters": Variant("(sss)", ("org.example.Other", OWNER_A, OWNER_B))},
            {"ticket": self.close},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(self.owner_signal(**kwargs))
        self.assertEqual(seq, self.ingress.sequence)
        self.assertEqual(snapshot, self.ledger.snapshot)
        self.assertTrue(self.ingress.mutation_ready)

    def test_malformed_authenticated_owner_signal_faults_binding(self):
        for variant in (
            BrokenVariant(), Variant("(uu)", (1, 2)), Variant("(sss)", [SERVICE, OWNER_A, OWNER_B]),
            Variant("(sss)", (SERVICE, OWNER_A)), Variant("(sss)", (SERVICE, OWNER_A, 3)),
            Variant("(sss)", (SERVICE, OWNER_A, OWNER_A)), Variant("(sss)", (SERVICE, "well.known", OWNER_B)),
        ):
            with self.subTest(variant=variant):
                if self.ingress.subscriptions_ready:
                    self.ingress.retire(self.binding, self.connection)
                    self.binding = replace(self.binding, generation=self.binding.generation + 1)
                    self.owner, self.close = self.ingress.attach(self.binding, self.connection)
                elif self.ingress.sequence:
                    self.ingress.retire(self.binding, self.connection)
                    self.binding = replace(self.binding, generation=self.binding.generation + 1)
                    self.owner, self.close = self.ingress.attach(self.binding, self.connection)
                self.qualified()
                fault = self.owner_signal(parameters=variant)
                self.assertIsInstance(fault, IngressFault)
                self.assertFalse(self.ingress.subscriptions_ready)
                self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
                self.assertIsNone(self.owner_signal())

    def test_unknown_lookup_cannot_assert_continuity(self):
        self.qualified()
        slot = self.slot()
        self.lookup(OwnerStatus.UNKNOWN, None)
        self.assertFalse(self.ingress.mutation_ready)
        self.assertEqual(slot, self.ledger.active)
        result = self.lookup(continuity=True)
        self.assertFalse(result.evidence.continuity_confirmed)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)
        self.assertFalse(self.ledger.can_close(slot))

    def test_lookup_absence_not_equivalent_to_communication_failure(self):
        self.qualified()
        slot = self.slot()
        self.lookup(OwnerStatus.UNKNOWN, None)
        self.assertEqual(OWNER_A, self.ledger.snapshot.last_confirmed_owner)
        self.lookup(OwnerStatus.ABSENT, None)
        self.assertIsNone(self.ledger.snapshot.last_confirmed_owner)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)

    def test_closure_evidence_does_not_retire_or_acknowledge_slot(self):
        self.qualified()
        slot = self.slot()
        evidence = self.close_signal()
        self.assertIsInstance(evidence, CloseEvidence)
        self.assertEqual((92, 2), (evidence.notification_id, evidence.reason))
        self.assertEqual(self.binding, evidence.binding)
        self.assertEqual(slot.owner_epoch, evidence.owner_epoch)
        self.assertTrue(evidence.current_owner)
        self.assertTrue(evidence.subscriptions_ready)
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(SlotStatus.ACTIVE, self.ledger.entry(slot).status)

    def test_closure_during_lookup_retains_order_without_superseding_lookup(self):
        self.qualified()
        pending = self.ingress.begin_lookup(self.binding, self.connection)
        evidence = self.close_signal()
        self.assertGreater(evidence.sequence, pending.sequence)
        self.assertEqual(pending, self.ingress.pending_lookup)
        result = self.ingress.complete_lookup(
            pending, self.connection, OwnerEvidence(OwnerStatus.KNOWN, OWNER_A))
        self.assertGreater(result.sequence, evidence.sequence)

    def test_close_from_last_confirmed_owner_unknown_is_noncurrent_evidence(self):
        self.qualified()
        self.lookup(OwnerStatus.UNKNOWN, None)
        evidence = self.close_signal()
        self.assertIsInstance(evidence, CloseEvidence)
        self.assertFalse(evidence.current_owner)
        self.assertFalse(self.ingress.mutation_ready)
        self.assertIsNone(self.close_signal(sender=OWNER_B))

    def test_foreign_close_signals_are_ignored_even_with_matching_numeric_id(self):
        self.qualified()
        slot = self.slot()
        for kwargs in (
            {"sender": OWNER_B}, {"sender": DBUS_SERVICE}, {"path": DBUS_PATH},
            {"interface": DBUS_SERVICE}, {"member": "Other"}, {"ticket": self.owner},
        ):
            self.assertIsNone(self.close_signal(**kwargs))
        self.assertEqual(slot, self.ledger.active)

    def test_close_reason_unknown_preserved_for_later_adjudication(self):
        self.qualified()
        for reason in (0, 1, 2, 3, 4, 99, 0xffffffff):
            self.assertEqual(reason, self.close_signal(reason=reason).reason)

    def test_malformed_close_payload_from_qualified_sender_faults_binding(self):
        self.qualified()
        slot = self.slot()
        fault = self.close_signal(ident=True)
        self.assertIsInstance(fault, IngressFault)
        self.assertEqual(SignalKind.CLOSE, fault.kind)
        self.assertFalse(self.ingress.subscriptions_ready)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertFalse(self.ledger.can_close(slot))

    def test_foreign_malformed_close_cannot_fault_binding(self):
        self.qualified()
        self.assertIsNone(self.close_signal(sender=OWNER_B, parameters=BrokenVariant()))
        self.assertTrue(self.ingress.mutation_ready)

    def test_close_signal_after_retirement_is_inert(self):
        self.qualified()
        self.ingress.retire(self.binding, self.connection)
        self.assertIsNone(self.close_signal())
        self.assertIsNone(self.owner_signal())

    def test_evidence_immutable_and_nested_payload_validated(self):
        self.qualified()
        result = self.close_signal()
        change = self.owner_signal()
        for obj, field, value in (
            (self.owner, "kind", SignalKind.CLOSE),
            (result, "notification_id", 93),
            (change, "new", OWNER_A),
        ):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, field, value)
        with self.assertRaises(ValueError):
            replace(result, reason=True)
        with self.assertRaises(ValueError):
            replace(change, evidence=OwnerEvidence(OwnerStatus.KNOWN, OWNER_A))

    def test_owner_thread_required(self):
        self.qualified()
        errors = []
        def other():
            for action in (
                lambda: self.ingress.mutation_ready,
                lambda: self.ingress.begin_lookup(self.binding, self.connection),
                self.owner_signal, self.close_signal,
                lambda: self.ingress.retire(self.binding, self.connection),
            ):
                try:
                    action()
                except RuntimeError:
                    errors.append(True)
        thread = Thread(target=other)
        thread.start()
        thread.join(1)
        self.assertEqual([True] * 5, errors)
        self.assertTrue(self.ingress.mutation_ready)

    def test_wire_stamps_share_signal_order_and_reject_foreign_binding(self):
        self.qualified()
        first = self.ingress.wire_stamp(self.binding, self.connection)
        event = self.close_signal()
        second = self.ingress.wire_stamp(self.binding, self.connection)
        self.assertLess(first.sequence, event.sequence)
        self.assertLess(event.sequence, second.sequence)
        self.assertIs(event, self.ingress.latest_signal)
        self.assertEqual(1, self.ingress.signal_count)
        self.assertIsNone(self.ingress.wire_stamp(self.binding, FakeConnection()))
        self.ingress.retire(self.binding, self.connection)
        self.assertIsNone(self.ingress.wire_stamp(self.binding, self.connection))

    def test_abandoned_lookup_cannot_change_owner(self):
        self.qualified()
        ticket = self.ingress.begin_lookup(self.binding, self.connection)
        self.assertTrue(self.ingress.abandon_lookup(ticket, self.connection))
        self.assertFalse(self.ingress.abandon_lookup(ticket, self.connection))
        self.assertIsNone(self.ingress.complete_lookup(
            ticket, self.connection, OwnerEvidence(OwnerStatus.KNOWN, OWNER_B)))
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.assertFalse(self.ingress.mutation_ready)

    def test_historical_sender_requires_retained_exposure(self):
        self.qualified()
        self.assertFalse(self.ingress.watch_historical_sender(
            self.binding, self.connection, OWNER_B))
        slot = self.slot()
        self.assertTrue(self.ingress.watch_historical_sender(
            self.binding, self.connection, OWNER_A))
        self.owner_signal()
        event = self.close_signal()
        self.assertFalse(event.current_owner)
        self.assertEqual(slot.owner, event.sender)
        self.assertIsNone(self.close_signal(parameters=BrokenVariant()))
        self.assertTrue(self.ingress.subscriptions_ready)
        self.assertTrue(self.ingress.watch_historical_sender(
            self.binding, self.connection, None))
        self.assertIsNone(self.close_signal())

    def test_control_evidence_ingress_has_no_accumulating_event_queue(self):
        self.qualified()
        start = self.ingress.sequence
        for _ in range(1000):
            self.assertIsInstance(self.close_signal(), CloseEvidence)
        self.assertEqual(start + 1000, self.ingress.sequence)
        self.assertEqual(0, self.ledger.ledger_count)
        self.assertIsNone(self.ingress.pending_lookup)


if __name__ == "__main__":
    unittest.main()
