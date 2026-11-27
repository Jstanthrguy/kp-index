"""KPA-04C2B composition tests with deterministic fake wire and signal ingress."""
from dataclasses import replace
import unittest

from space_weather_monitor.notification_async_transport import (
    AsyncNotificationTransport, Exposure, NotificationRequest, Operation,
    ReplyKind, Stage, Status, TransactionId, WireReply, RetiredReply,
)
from space_weather_monitor.notification_independent import IndependentKind, IndependentOutcome
from space_weather_monitor.notification_ownership import (
    IndependentStatus, BusBinding, NotificationOwnership, OwnerEvidence, OwnerStatus, SlotStatus,
)
from space_weather_monitor.notification_signal_ingress import NotificationSignalIngress
from space_weather_monitor.notification_reconciliation import (
    BoundNotificationDriver, EARLY_CLOSE_CAPACITY, NotificationReconciler, OutcomeKind,
)
from space_weather_monitor.notification_transport import (
    DBUS_PATH, DBUS_SERVICE, INTERFACE, PATH, SERVICE,
)


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class Connection:
    def get_guid(self):
        return "a" * 32

    def get_unique_name(self):
        return ":1.100"

    def is_closed(self):
        return False


class Variant:
    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def get_type_string(self):
        return self.signature

    def unpack(self):
        return self.value


class Driver:
    def __init__(self, connection):
        self.connection = connection
        self.calls = []
        self.cancelled = []

    def start(self, stage, request, owner, timeout_ms, done):
        self.calls.append((stage, request, owner, done))
        index = len(self.calls) - 1
        return lambda: self.cancelled.append(index)

    def reply(self, value=None, kind=ReplyKind.OK, index=-1):
        self.calls[index][-1](WireReply(kind, value))


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.conn = Connection()
        self.binding = BusBinding("session", 1, "a" * 32, ":1.100")
        self.ledger = NotificationOwnership("session")
        self.ingress = NotificationSignalIngress(self.ledger)
        self.owner_ticket, self.close_ticket = self.ingress.attach(self.binding, self.conn)
        for ticket, handle in ((self.owner_ticket, 17), (self.close_ticket, 18)):
            self.ingress.register_local(ticket, self.conn, handle)
            self.ingress.begin_match(ticket, self.conn, handle)
            self.ingress.confirm_match(ticket, self.conn, handle)
        ticket = self.ingress.begin_lookup(self.binding, self.conn)
        self.ingress.complete_lookup(ticket, self.conn, OwnerEvidence(OwnerStatus.KNOWN, ":1.42"))
        self.recon = NotificationReconciler(self.ledger, self.ingress, self.binding, self.conn, 1)
        self.raw = Driver(self.conn)
        self.driver = BoundNotificationDriver(
            self.raw, self.ingress, self.recon, self.binding, self.conn, clock=self.clock)
        self.transport = AsyncNotificationTransport("session", self.driver, clock=self.clock)
        self.seq = 0

    def request(self, **kwargs):
        self.seq += 1
        values = dict(identity=TransactionId("session", self.seq), operation=Operation.PUBLISH,
                      origin="production", kind="kp_notification", admitted_at=self.clock(),
                      config_revision=1, snapshot_generation=1, title="Kp alert", body="Kp 6",
                      episode=1, kp_class=6)
        values.update(kwargs)
        return NotificationRequest(**values)

    def pump(self):
        batch = self.transport.advance(self.recon.authorize)
        outcomes = []
        for result in batch.results:
            out = self.recon.terminal(result)
            if out is not None:
                outcomes.append(out)
        if batch.retired is not None:
            out = self.recon.late(batch.retired)
            if out is not None:
                outcomes.append(out)
        return batch, outcomes

    def launch(self, request=None):
        req = request or self.request()
        self.assertTrue(self.transport.submit(req).accepted)
        self.pump()
        self.assertEqual(Stage.CONNECT, self.raw.calls[-1][0])
        self.raw.reply()
        self.pump()
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])
        return req

    def mutate(self, request=None, owner=":1.42"):
        req = self.launch(request)
        self.raw.reply(owner)
        batch, outcomes = self.pump()
        self.assertEqual([], outcomes)
        self.assertEqual((), batch.results)
        self.assertEqual(Stage.MUTATE, self.raw.calls[-1][0])
        return req

    def finish(self, ident=92, owner=":1.42"):
        self.raw.reply(ident)
        self.pump()
        self.assertEqual(Stage.OWNER_AFTER, self.raw.calls[-1][0])
        self.raw.reply(owner)
        batch, outcomes = self.pump()
        self.assertEqual(1, len(batch.results))
        self.assertEqual(1, len(outcomes))
        return batch.results[0], outcomes[0]

    def close(self, ident=92, reason=2, sender=":1.42"):
        evidence = self.ingress.notification_closed(
            self.close_ticket, self.conn, sender, PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (ident, reason)))
        return self.recon.closure(evidence) if evidence is not None else None

    def change(self, old=":1.42", new=":1.50"):
        evidence = self.ingress.owner_changed(
            self.owner_ticket, self.conn, DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE,
            "NameOwnerChanged", Variant("(sss)", (SERVICE, old, new)))
        self.assertTrue(self.recon.control(evidence))
        return evidence

    def adopt(self):
        self.mutate()
        _, out = self.finish()
        self.assertEqual(OutcomeKind.ADOPTED, out.kind)
        return out.slot

    def existing(self, slot, operation=Operation.PUBLISH):
        return self.request(operation=operation, origin="control" if operation is Operation.CLOSE else "production",
                            notification_id=slot.notification_id, expected_owner=slot.owner,
                            owner_epoch=slot.owner_epoch, slot_generation=slot.generation,
                            episode=slot.episode)

    def test_bound_publication_adopts_and_duplicate_terminal_inert(self):
        req = self.mutate()
        result, out = self.finish()
        self.assertEqual(req.identity, out.identity)
        self.assertEqual(OutcomeKind.ADOPTED, out.kind)
        self.assertEqual(92, self.ledger.active.notification_id)
        self.assertEqual(self.binding.guid, out.slot.bus_guid)
        self.assertIsNone(self.recon.terminal(result))
        self.assertIsNone(self.recon.active_identity)

    def test_early_close_before_reply_tombstones_not_adopts(self):
        self.mutate()
        self.assertIsNone(self.close())
        self.assertEqual(1, self.recon.early_count)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.CLOSED, out.kind)
        self.assertTrue(out.dismissal_candidate)
        self.assertEqual(1, out.episode)
        self.assertEqual(2, out.closure_evidence.reason)
        self.assertEqual(self.binding, out.closure_evidence.binding)
        self.assertIsNone(self.ledger.active)
        self.assertTrue(self.ledger.has_wire_history(self.binding.guid, ":1.42", 92))
        self.assertIsNone(self.close())

    def test_early_close_after_mutation_reply_before_owner_after(self):
        self.mutate()
        self.raw.reply(92)
        self.pump()
        self.close(reason=1)
        self.raw.reply(":1.42")
        _, outcomes = self.pump()
        self.assertEqual(OutcomeKind.CLOSED, outcomes[0].kind)
        self.assertFalse(outcomes[0].dismissal_candidate)
        self.assertIsNone(self.ledger.active)

    def test_unrelated_early_close_does_not_retire_returned_id(self):
        self.mutate()
        self.close(93)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.ADOPTED, out.kind)
        self.assertEqual(92, self.ledger.active.notification_id)

    def test_duplicate_early_close_is_single_evidence(self):
        self.mutate()
        self.close()
        self.close()
        self.assertEqual(1, self.recon.early_count)
        _, out = self.finish()
        self.assertTrue(out.dismissal_candidate)

    def test_conflicting_early_reasons_fail_closed(self):
        self.mutate()
        self.close(reason=1)
        self.close(reason=2)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertFalse(out.dismissal_candidate)
        self.assertTrue(self.recon.unresolved)
        self.assertIsNone(self.ledger.active)

    def test_unknown_early_reason_is_uncertain(self):
        self.mutate()
        self.close(reason=4)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.unresolved)

    def test_early_evidence_capacity_does_not_silently_evict(self):
        self.mutate()
        for ident in range(1, EARLY_CLOSE_CAPACITY + 2):
            self.close(ident)
        self.assertEqual(EARLY_CLOSE_CAPACITY, self.recon.early_count)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.unresolved)
        self.assertIsNone(self.ledger.active)

    def test_owner_change_during_publication_rejects_adoption(self):
        self.mutate()
        self.change()
        self.raw.reply(92)
        self.pump()
        self.raw.reply(":1.50")
        _, outcomes = self.pump()
        self.assertEqual(OutcomeKind.UNCERTAIN, outcomes[0].kind)
        self.assertEqual(92, self.recon.cleanup_id)
        self.assertIsNone(self.ledger.active)
        self.assertIsNotNone(self.ledger.reservation)

    def test_same_owner_reacquisition_during_publication_not_authority(self):
        self.mutate()
        self.change(new="")
        self.change(old="", new=":1.42")
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNone(self.ledger.active)

    def test_rearm_during_publication_fences_old_episode(self):
        self.mutate()
        self.recon.rearm(2)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNone(self.ledger.active)
        self.assertTrue(self.recon.unresolved)

    def test_replacement_preserves_generation(self):
        slot = self.adopt()
        self.mutate(self.existing(slot))
        _, out = self.finish()
        self.assertEqual(OutcomeKind.REPLACED, out.kind)
        self.assertEqual(slot, out.slot)
        self.assertEqual(1, self.ledger.ledger_count)

    def test_closure_during_replacement_is_ambiguous(self):
        slot = self.adopt()
        self.mutate(self.existing(slot))
        self.close()
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertFalse(out.dismissal_candidate)
        self.assertEqual(SlotStatus.DETACHED, self.ledger.entry(slot).status)

    def test_rearm_during_replacement_never_revives_slot(self):
        slot = self.adopt()
        self.mutate(self.existing(slot))
        self.recon.rearm(2)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNone(self.ledger.active)
        self.assertEqual(slot, self.ledger.unretired)

    def test_unexpected_replacement_id_fences_both_exposures(self):
        slot = self.adopt()
        self.mutate(self.existing(slot))
        self.raw.reply(101)
        _, outcomes = self.pump()
        self.assertEqual(OutcomeKind.UNCERTAIN, outcomes[0].kind)
        self.assertEqual(101, self.recon.cleanup_id)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertIsNone(self.ledger.active)

    def test_qualified_close_with_signal_retires_no_dismissal(self):
        slot = self.adopt()
        self.recon.rearm(2)
        self.mutate(self.existing(slot, Operation.CLOSE))
        self.close(reason=3)
        _, out = self.finish(None)
        self.assertEqual(OutcomeKind.CLOSED, out.kind)
        self.assertFalse(out.dismissal_candidate)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)

    def test_close_reply_alone_does_not_establish_retirement(self):
        slot = self.adopt()
        self.recon.rearm(2)
        self.mutate(self.existing(slot, Operation.CLOSE))
        _, out = self.finish(None)
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertEqual(slot, self.ledger.unretired)

    def test_idle_current_dismissal_is_candidate_once(self):
        slot = self.adopt()
        out = self.close()
        self.assertEqual(OutcomeKind.CLOSED, out.kind)
        self.assertTrue(out.dismissal_candidate)
        self.assertIsNone(self.close())
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)

    def test_retiring_slot_dismissal_has_no_ack_authority(self):
        slot = self.adopt()
        self.recon.rearm(2)
        out = self.close()
        self.assertEqual(OutcomeKind.CLOSED, out.kind)
        self.assertFalse(out.dismissal_candidate)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)

    def test_historical_sender_close_is_cleanup_only(self):
        slot = self.adopt()
        self.change()
        out = self.close()
        self.assertEqual(OutcomeKind.CLEANUP_ONLY, out.kind)
        self.assertFalse(out.dismissal_candidate)
        self.assertEqual(slot, self.ledger.unretired)

    def test_late_mutation_reply_after_cancel_never_adopts(self):
        req = self.mutate()
        result = self.transport.cancel_active("cancelled")
        out = self.recon.terminal(result)
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.raw.reply(92)
        batch, outcomes = self.pump()
        self.assertEqual(OutcomeKind.CLEANUP_ONLY, outcomes[0].kind)
        self.assertEqual(req.identity, outcomes[0].identity)
        self.assertEqual(92, self.recon.cleanup_id)
        self.assertIsNone(self.recon.late(batch.retired))
        self.assertIsNone(self.ledger.active)

    def test_late_unbound_callback_never_establishes_cleanup_identity(self):
        self.mutate()
        result = self.transport.cancel_active()
        self.recon.terminal(result)
        self.raw.connection = Connection()
        self.raw.reply(92)
        _, outcomes = self.pump()
        self.assertEqual([], outcomes)
        self.assertIsNone(self.recon.cleanup_id)
        self.assertTrue(self.recon.unresolved)

    def test_cancelled_owner_lookup_cannot_restore_ready(self):
        self.launch()
        self.transport.cancel_active()
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.raw.reply(":1.50")
        self.pump()
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)
        self.assertFalse(self.ingress.mutation_ready)

    def test_timed_out_owner_lookup_callback_before_pump_is_inert(self):
        self.launch()
        self.clock.now += 5
        self.raw.reply(":1.50")
        batch, _ = self.pump()
        self.assertEqual(Status.FAILED, batch.results[0].status)
        self.assertEqual(OwnerStatus.UNKNOWN, self.ledger.snapshot.status)

    def test_owner_signal_supersedes_pending_lookup(self):
        self.launch()
        self.change()
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.FAILED, batch.results[0].status)
        self.assertEqual(OwnerStatus.KNOWN, self.ledger.snapshot.status)
        self.assertEqual(":1.50", self.ledger.snapshot.owner)
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])

    def test_connection_change_before_send_is_not_adoption(self):
        self.launch()
        self.raw.connection = Connection()
        self.raw.reply(":1.42")
        batch, outcomes = self.pump()
        self.assertEqual(Status.FAILED, batch.results[0].status)
        self.assertEqual([], outcomes)
        self.assertIsNone(self.ledger.active)

    def test_recycled_id_is_not_adopted_even_with_matching_early_close(self):
        self.adopt()
        self.close()
        self.mutate()
        self.close()
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.unresolved)

    def test_unresolved_terminal_blocks_next_mutation(self):
        self.mutate()
        result = self.transport.cancel_active()
        self.recon.terminal(result)
        self.raw.reply(92)
        self.pump()
        self.launch()
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.SUPPRESSED, batch.results[0].status)
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])
        self.assertTrue(self.recon.unresolved)

    def test_unconsumed_ingress_signal_fences_adoption(self):
        self.mutate()
        event = self.ingress.notification_closed(
            self.close_ticket, self.conn, ":1.42", PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (92, 2)))
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.signal_gap)
        self.assertTrue(self.recon.unresolved_evidence.signal_gap)
        self.assertIsNone(self.ledger.active)
        self.assertEqual(OutcomeKind.CLEANUP_ONLY, self.recon.closure(event).kind)

    def test_skipped_signal_is_detected_even_if_latest_is_consumed(self):
        self.mutate()
        self.ingress.notification_closed(
            self.close_ticket, self.conn, ":1.42", PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (93, 1)))
        self.close()
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.signal_gap)

    def test_forged_signal_copy_does_not_consume_real_evidence(self):
        self.mutate()
        event = self.ingress.notification_closed(
            self.close_ticket, self.conn, ":1.42", PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (92, 2)))
        self.assertIsNone(self.recon.closure(replace(event, reason=1)))
        self.assertEqual(0, self.recon.early_count)
        self.recon.closure(event)
        _, out = self.finish()
        self.assertTrue(out.dismissal_candidate)

    def test_late_unrelated_close_retained_without_cleanup_authority(self):
        self.mutate()
        self.recon.terminal(self.transport.cancel_active())
        self.assertIsNone(self.close(93))
        self.raw.reply(92)
        self.pump()
        self.assertIsNone(self.close(94))
        event = self.close(92)
        self.assertEqual(OutcomeKind.CLEANUP_ONLY, event.kind)
        evidence = self.recon.unresolved_evidence
        self.assertEqual(92, evidence.returned_id)
        self.assertEqual((93, 94, 92), tuple(e.notification_id for e in evidence.early))
        self.assertEqual(self.binding, evidence.mutation.submitted.binding)
        self.assertEqual(Status.UNCERTAIN, evidence.terminal_result.status)
        self.assertEqual(evidence.request.identity, evidence.terminal_result.identity)
        self.assertFalse(event.dismissal_candidate)

    def test_unbound_terminal_id_cannot_be_cleanup_identity(self):
        self.mutate()
        result = self.transport.cancel_active()
        forged = replace(result, exposure=Exposure.REPLY_RECEIVED, returned_id=98)
        out = self.recon.terminal(forged)
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNone(self.recon.cleanup_id)

    def uncertain_new(self):
        self.mutate()
        self.recon.rearm(2)
        _, outcome = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, outcome.kind)
        self.assertTrue(self.recon.unresolved)

    def queue_recovery(self):
        self.seq += 1
        return self.recon.queue_cleanup(self.transport, TransactionId("session", self.seq))

    def cleanup_mutate(self):
        self.assertTrue(self.queue_recovery().accepted)
        self.pump()
        self.assertEqual(Stage.CONNECT, self.raw.calls[-1][0])
        self.raw.reply()
        self.pump()
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])
        self.raw.reply(":1.42")
        self.pump()
        self.assertEqual(Stage.MUTATE, self.raw.calls[-1][0])
        req = self.raw.calls[-1][1]
        self.assertEqual(Operation.CLOSE, req.operation)
        self.assertEqual("kp_cleanup", req.kind)
        return req

    def cleanup_complete(self):
        self.raw.reply()
        self.pump()
        self.assertEqual(Stage.OWNER_AFTER, self.raw.calls[-1][0])
        self.raw.reply(":1.42")
        batch, outcomes = self.pump()
        self.assertEqual(Status.COMPLETED, batch.results[0].status)
        self.assertEqual(OutcomeKind.CLEANUP_ONLY, outcomes[0].kind)
        self.assertFalse(outcomes[0].dismissal_candidate)

    def test_rearm_new_exposure_cleanup_resolves_with_signal_and_callback(self):
        self.uncertain_new()
        authority = self.recon.begin_cleanup(self.transport)
        self.assertEqual((92,), tuple(t.notification_id for t in authority.targets))
        req = self.cleanup_mutate()
        self.assertEqual(authority.origin, req.cleanup_origin)
        self.assertEqual(authority.deadline, req.cleanup_deadline)
        self.close(reason=3)
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.cleanup_complete()
        result = self.recon.resolve_cleanup(self.transport)
        self.assertEqual(OutcomeKind.RECOVERED, result.kind)
        self.assertFalse(result.dismissal_candidate)
        self.assertIsNone(self.ledger.active)
        self.assertIsNone(self.ledger.reservation)
        self.assertTrue(self.ledger.has_wire_history(self.binding.guid, ":1.42", 92))
        self.assertFalse(self.recon.unresolved)

    def test_cleanup_method_reply_without_signal_keeps_exposure(self):
        self.uncertain_new()
        self.recon.begin_cleanup(self.transport)
        self.cleanup_mutate()
        self.cleanup_complete()
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.assertTrue(self.recon.unresolved)
        self.assertIsNone(self.queue_recovery())
        self.close(reason=3)
        self.assertEqual(OutcomeKind.RECOVERED, self.recon.resolve_cleanup(self.transport).kind)

    def test_cancelled_cleanup_with_matching_signal_remains_uncertain(self):
        self.uncertain_new()
        self.recon.begin_cleanup(self.transport)
        self.cleanup_mutate()
        self.close(reason=3)
        terminal = self.transport.cancel_active()
        self.recon.terminal(terminal)
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.raw.reply()
        self.pump()
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.assertTrue(self.recon.unresolved)

    def test_late_original_callback_must_drain_before_cleanup(self):
        self.mutate()
        self.recon.terminal(self.transport.cancel_active())
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.raw.reply(92)
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.pump()
        self.assertIsNotNone(self.recon.begin_cleanup(self.transport))
        self.cleanup_mutate()
        self.close(reason=3)
        self.cleanup_complete()
        self.assertEqual(OutcomeKind.RECOVERED, self.recon.resolve_cleanup(self.transport).kind)

    def test_foreign_idle_executor_cannot_authorize_cleanup(self):
        self.mutate()
        self.recon.terminal(self.transport.cancel_active())
        foreign = AsyncNotificationTransport("session", Driver(self.conn), clock=self.clock)
        self.assertTrue(foreign.recovery_idle)
        self.assertIsNone(self.recon.begin_cleanup(foreign))
        self.raw.reply(92)
        self.pump()
        self.assertIsNone(self.recon.begin_cleanup(foreign))

    def test_unexpected_replacement_requires_both_independent_retirements(self):
        slot = self.adopt()
        self.mutate(self.existing(slot))
        self.raw.reply(101)
        self.pump()
        authority = self.recon.begin_cleanup(self.transport)
        self.assertEqual((92, 101), tuple(t.notification_id for t in authority.targets))
        first = self.cleanup_mutate()
        self.assertEqual(92, first.notification_id)
        self.close(92, 3)
        self.cleanup_complete()
        self.assertEqual((92,), self.recon.cleanup_retired_ids)
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.clock.now += 4
        second = self.cleanup_mutate()
        self.assertEqual(101, second.notification_id)
        self.assertEqual(first.cleanup_deadline, second.cleanup_deadline)
        self.close(101, 3)
        self.cleanup_complete()
        self.assertEqual(OutcomeKind.RECOVERED, self.recon.resolve_cleanup(self.transport).kind)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)
        self.assertTrue(self.ledger.has_wire_history(self.binding.guid, ":1.42", 101))
        self.assertEqual(2, self.ledger.ledger_count)

    def test_recycled_returned_id_cannot_be_cleanup_target(self):
        self.adopt()
        self.close()
        self.mutate()
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNone(self.recon.begin_cleanup(self.transport))

    def test_owner_handover_fences_cleanup_even_with_known_id(self):
        self.mutate()
        self.change()
        self.raw.reply(92)
        self.pump()
        self.raw.reply(":1.50")
        self.pump()
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.assertTrue(self.recon.unresolved)

    def test_owner_handover_between_cleanup_queue_and_mutation(self):
        self.uncertain_new()
        self.recon.begin_cleanup(self.transport)
        self.assertTrue(self.queue_recovery().accepted)
        self.pump()
        self.raw.reply()
        self.pump()
        self.change()
        self.raw.reply(":1.50")
        batch, _ = self.pump()
        self.assertEqual(Status.FAILED, batch.results[0].status)
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))

    def test_cleanup_shared_deadline_does_not_reset(self):
        self.uncertain_new()
        authority = self.recon.begin_cleanup(self.transport)
        self.clock.now = authority.deadline - 1
        self.assertTrue(self.queue_recovery().accepted)
        self.pump()
        self.clock.now = authority.deadline
        batch, _ = self.pump()
        self.assertEqual(Status.FAILED, batch.results[0].status)
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.queue_recovery())

    def test_ambiguous_pre_reply_replacement_close_prevents_second_close(self):
        slot = self.adopt()
        self.mutate(self.existing(slot))
        self.close(reason=2)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNotNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.queue_recovery())
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))

    def test_original_close_awaits_passive_signal_without_repeat_send(self):
        slot = self.adopt()
        self.recon.rearm(2)
        self.mutate(self.existing(slot, Operation.CLOSE))
        _, out = self.finish(None)
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNotNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.queue_recovery())
        self.close(reason=3)
        self.assertEqual(OutcomeKind.RECOVERED, self.recon.resolve_cleanup(self.transport).kind)
        self.assertEqual(SlotStatus.RETIRED, self.ledger.entry(slot).status)

    def test_ambiguous_original_close_with_signal_cannot_release(self):
        slot = self.adopt()
        self.recon.rearm(2)
        self.mutate(self.existing(slot, Operation.CLOSE))
        self.close(reason=3)
        self.recon.terminal(self.transport.cancel_active())
        self.raw.reply(kind=ReplyKind.ERROR)
        self.pump()
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.assertTrue(self.recon.unresolved)
        self.assertEqual(slot, self.ledger.unretired)

    def test_passive_early_close_recovery_has_no_dismissal_authority(self):
        self.mutate()
        self.close(reason=2)
        self.recon.rearm(2)
        _, out = self.finish()
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertIsNotNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.queue_recovery())
        recovered = self.recon.resolve_cleanup(self.transport)
        self.assertEqual(OutcomeKind.RECOVERED, recovered.kind)
        self.assertFalse(recovered.dismissal_candidate)

    def test_missing_signal_blocks_cleanup_release(self):
        self.uncertain_new()
        self.recon.begin_cleanup(self.transport)
        self.cleanup_mutate()
        self.ingress.notification_closed(
            self.close_ticket, self.conn, ":1.42", PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (93, 1)))
        self.close(reason=3)
        self.cleanup_complete()
        self.assertIsNone(self.recon.resolve_cleanup(self.transport))
        self.assertTrue(self.recon.signal_gap)

    def test_cleanup_runs_ahead_of_saturated_ordinary_queue(self):
        self.uncertain_new()
        for _ in range(16):
            self.assertTrue(self.transport.submit(self.request(episode=2)).accepted)
        authority = self.recon.begin_cleanup(self.transport)
        self.assertIsNotNone(authority)
        req = self.cleanup_mutate()
        self.assertEqual(92, req.notification_id)
        self.assertEqual(16, self.transport.waiting_count)
        self.close(reason=3)
        self.cleanup_complete()
        self.assertEqual(OutcomeKind.RECOVERED, self.recon.resolve_cleanup(self.transport).kind)
        self.assertEqual(16, self.transport.waiting_count)

    def test_unminted_cleanup_request_never_reaches_mutation(self):
        self.uncertain_new()
        authority = self.recon.begin_cleanup(self.transport)
        req = self.request(operation=Operation.CLOSE, origin="control", kind="kp_cleanup",
                           expected_owner=":1.42", owner_epoch=authority.epoch,
                           slot_generation=1, notification_id=999,
                           cleanup_origin=authority.origin, cleanup_deadline=authority.deadline)
        self.launch(req)
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.SUPPRESSED, batch.results[0].status)
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])
        self.assertTrue(self.recon.unresolved)

    def independent_request(self, manual=False, **kwargs):
        values = dict(origin="manual" if manual else "production",
                      kind="test" if manual else "official_alert",
                      episode=None, kp_class=None, official_key="" if manual else "NOAA:key")
        values.update(kwargs)
        return self.request(**values)

    def independent_entry(self, ident):
        return self.ledger.independent_entry(self.binding.guid, ":1.42", ident)

    def test_official_and_manual_publication_preserve_kp_slot(self):
        slot = self.adopt()
        snapshot = self.ledger.snapshot
        for manual, ident in ((False, 101), (True, 102)):
            req = self.mutate(self.independent_request(manual))
            _, out = self.finish(ident)
            self.assertIsInstance(out, IndependentOutcome)
            self.assertEqual(IndependentKind.PUBLISHED, out.kind)
            self.assertEqual(req.identity, out.identity)
            self.assertEqual("manual" if manual else "official", out.origin)
            self.assertFalse(hasattr(out, "dismissal_candidate"))
            self.assertEqual(slot, self.ledger.active)
            self.assertEqual(snapshot, self.ledger.snapshot)
            self.assertEqual(0, req.notification_id)
        self.assertEqual(3, self.ledger.ledger_count)

    def test_independent_closure_not_kp_ack_or_retirement(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.finish(101)
        snap = self.ledger.snapshot
        out = self.close(101, 2)
        self.assertEqual(IndependentKind.CLOSED, out.kind)
        self.assertEqual(IndependentStatus.RETIRED, self.independent_entry(101).status)
        self.assertIsNone(self.close(101, 2))
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(snap, self.ledger.snapshot)
        kp = self.close(92, 2)
        self.assertTrue(kp.dismissal_candidate)

    def test_independent_early_close_without_kp_ack(self):
        slot = self.adopt()
        self.mutate(self.independent_request(True))
        self.assertIsNone(self.close(101, 2))
        _, out = self.finish(101)
        self.assertEqual(IndependentKind.CLOSED, out.kind)
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(IndependentStatus.RETIRED, self.independent_entry(101).status)
        self.assertIsNone(self.recon.take_deferred_kp_outcome())

    def test_genuine_kp_close_deferred_until_independent_distinct_id(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.assertIsNone(self.close(92, 2))
        self.assertEqual(slot, self.ledger.active)
        _, out = self.finish(101)
        self.assertEqual(IndependentKind.PUBLISHED, out.kind)
        self.assertIsNone(self.ledger.active)
        deferred = self.recon.take_deferred_kp_outcome()
        self.assertEqual(slot, deferred.slot)
        self.assertTrue(deferred.dismissal_candidate)
        self.assertEqual(1, deferred.episode)
        self.assertIsNone(self.recon.take_deferred_kp_outcome())

    def test_deferred_kp_ack_loses_authority_after_rearm(self):
        self.adopt()
        self.mutate(self.independent_request())
        self.close(92, 2)
        self.finish(101)
        self.recon.rearm(2)
        deferred = self.recon.take_deferred_kp_outcome()
        self.assertFalse(deferred.dismissal_candidate)

    def test_independent_collision_with_active_kp_never_acknowledges(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.assertIsNone(self.close(92, 2))
        _, out = self.finish(92)
        self.assertEqual(IndependentKind.COLLISION, out.kind)
        self.assertEqual(slot, out.kp_conflict)
        self.assertIsNone(self.recon.take_deferred_kp_outcome())
        self.assertIsNone(self.ledger.active)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertTrue(self.recon.identity_collision)
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.close(92, 2))

    def test_official_collision_with_retired_kp_id_not_success(self):
        self.adopt()
        self.close(92, 1)
        self.mutate(self.independent_request())
        _, out = self.finish(92)
        self.assertEqual(IndependentKind.COLLISION, out.kind)
        self.assertIsNone(out.kp_conflict)
        self.assertIsNone(self.independent_entry(92))

    def test_kp_collision_with_independent_retired_id_fences_cleanup(self):
        self.mutate(self.independent_request())
        self.finish(101)
        self.close(101, 1)
        self.mutate()
        _, out = self.finish(101)
        self.assertEqual(OutcomeKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.identity_collision)
        self.assertEqual(IndependentStatus.UNCERTAIN, self.independent_entry(101).status)
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.ledger.active)

    def test_unexpected_kp_replacement_id_collides_with_independent(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.finish(101)
        self.mutate(self.existing(slot))
        self.raw.reply(101)
        _, outcomes = self.pump()
        self.assertEqual(OutcomeKind.UNCERTAIN, outcomes[0].kind)
        self.assertTrue(self.recon.identity_collision)
        self.assertEqual(slot, self.ledger.unretired)
        self.assertIsNone(self.recon.begin_cleanup(self.transport))

    def test_known_independent_failure_does_not_fence_kp(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.raw.reply(101)
        self.pump()
        self.recon.terminal(self.transport.cancel_active())
        # Owner-after cancellation separately suspends owner continuity.
        # The independent result must not become a Kp episode result.
        self.assertIsNotNone(self.independent_entry(101))
        self.assertEqual(IndependentStatus.UNCERTAIN, self.independent_entry(101).status)
        self.assertFalse(self.recon.unresolved)
        self.assertFalse(self.recon.independent_unresolved)
        self.assertFalse(self.recon.identity_collision)
        self.assertEqual(slot, self.ledger.unretired)

    def test_unknown_independent_identity_blocks_shared_send_not_kp_uncertainty(self):
        slot = self.adopt()
        req = self.mutate(self.independent_request())
        result = self.transport.cancel_active()
        out = self.recon.terminal(result)
        self.assertEqual(IndependentKind.UNCERTAIN, out.kind)
        self.assertEqual(req.identity, out.identity)
        self.assertTrue(self.recon.independent_unresolved)
        self.assertFalse(self.recon.unresolved)
        self.assertEqual(slot, self.ledger.active)
        self.assertIsNone(self.close(92, 2))
        self.raw.reply(kind=ReplyKind.ERROR)
        self.pump()
        self.launch(self.existing(slot))
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.SUPPRESSED, batch.results[0].status)
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])
        self.assertIsNone(self.recon.begin_cleanup(self.transport))
        self.assertIsNone(self.recon.take_deferred_kp_outcome())

    def test_late_distinct_independent_id_only_retains_uncertainty(self):
        slot = self.adopt()
        req = self.mutate(self.independent_request(True))
        out = self.recon.terminal(self.transport.cancel_active())
        self.assertEqual(IndependentKind.UNCERTAIN, out.kind)
        self.raw.reply(101)
        batch, outcomes = self.pump()
        self.assertEqual(IndependentKind.LATE_ID, outcomes[0].kind)
        self.assertEqual(req.identity, outcomes[0].identity)
        self.assertEqual(IndependentStatus.UNCERTAIN, self.independent_entry(101).status)
        self.assertIsNone(self.recon.late(batch.retired))
        self.assertFalse(self.recon.independent_unresolved)
        self.assertEqual(slot, self.ledger.active)
        self.mutate(self.existing(slot))
        self.assertEqual(OutcomeKind.REPLACED, self.finish(92)[1].kind)

    def test_late_independent_collision_is_not_cleanup_authority(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.recon.terminal(self.transport.cancel_active())
        self.raw.reply(92)
        _, outcomes = self.pump()
        self.assertEqual(IndependentKind.COLLISION, outcomes[0].kind)
        self.assertEqual(slot, outcomes[0].kp_conflict)
        self.assertIsNone(self.recon.begin_cleanup(self.transport))

    def test_kp_rearm_does_not_cancel_independent_delivery(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.close(101, 1)
        self.recon.rearm(2)
        _, out = self.finish(101)
        self.assertEqual(IndependentKind.CLOSED, out.kind)
        self.assertEqual(slot, self.ledger.retiring)
        self.assertIsNone(self.recon.take_deferred_kp_outcome())

    def test_independent_closure_during_kp_replacement_routes_separately(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        self.finish(101)
        self.mutate(self.existing(slot))
        out = self.close(101, 2)
        self.assertEqual(IndependentKind.CLOSED, out.kind)
        self.assertEqual(0, self.recon.early_count)
        self.assertEqual(OutcomeKind.REPLACED, self.finish(92)[1].kind)

    def test_independent_request_cannot_use_kp_slot_as_replacement_or_close(self):
        slot = self.adopt()
        req = self.independent_request(notification_id=92, expected_owner=slot.owner,
                                       owner_epoch=slot.owner_epoch, slot_generation=slot.generation)
        self.launch(req)
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.SUPPRESSED, batch.results[0].status)
        req = replace(self.existing(slot, Operation.CLOSE), kind="official_alert",
                      official_key="NOAA:key")
        self.launch(req)
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.SUPPRESSED, batch.results[0].status)
        self.assertEqual(slot, self.ledger.active)

    def test_independent_fifo_and_capacity_shared_with_kp(self):
        requests = [self.request() if i % 2 == 0 else self.independent_request()
                    for i in range(16)]
        for req in requests:
            self.assertTrue(self.transport.submit(req).accepted)
        self.assertEqual(Status.SATURATED,
                         self.transport.submit(self.independent_request(True)).result.status)
        self.assertFalse(self.transport.control_waiting)
        self.pump()
        self.assertEqual(requests[0], self.raw.calls[-1][1])

    def test_known_independent_timeout_preserves_qualified_kp_authority(self):
        slot = self.adopt()
        snap = self.ledger.snapshot
        self.mutate(self.independent_request())
        self.clock.now += 5
        self.raw.reply(101)
        _, outcomes = self.pump()
        self.assertEqual(IndependentKind.UNCERTAIN, outcomes[0].kind)
        self.assertEqual(101, outcomes[0].notification_id)
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(snap, self.ledger.snapshot)
        self.assertFalse(self.recon.shared_identity_fenced)
        self.assertFalse(self.recon.independent_unresolved)
        self.assertTrue(self.close(92, 2).dismissal_candidate)

    def test_independent_continuity_loss_does_not_assert_retirement(self):
        self.mutate(self.independent_request())
        self.finish(101)
        self.launch(self.request())
        self.raw.reply(kind=ReplyKind.ERROR)
        self.pump()
        self.launch(self.request())
        self.raw.reply(":1.42")
        self.pump()
        self.assertTrue(self.independent_entry(101).continuity_lost)
        self.assertIsNone(self.close(101, 2))
        self.assertEqual(IndependentStatus.UNCERTAIN, self.independent_entry(101).status)

    def test_independent_early_overflow_fails_closed(self):
        slot = self.adopt()
        self.mutate(self.independent_request())
        for ident in range(100, 133):
            self.close(ident, 1)
        _, out = self.finish(200)
        self.assertEqual(IndependentKind.UNCERTAIN, out.kind)
        self.assertTrue(self.recon.shared_identity_fenced)
        self.assertFalse(self.recon.identity_collision)
        self.assertIsNone(self.ledger.active)
        self.assertEqual(slot, self.ledger.unretired)

    def test_independent_publication_not_admitted(self):
        self.launch(self.request(origin="manual", episode=None, kp_class=None))
        self.raw.reply(":1.42")
        batch, _ = self.pump()
        self.assertEqual(Status.SUPPRESSED, batch.results[0].status)
        self.assertEqual(Stage.OWNER_BEFORE, self.raw.calls[-1][0])


if __name__ == "__main__":
    unittest.main()
