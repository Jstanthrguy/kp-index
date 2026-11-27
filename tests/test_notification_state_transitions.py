"""C3C: real C2 composition with fake wire, real isolated durable state."""
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_notification_reconciliation import Clock, Connection, Driver, Variant
from test_notification_persistence import state_for
from space_weather_monitor.notification_async_transport import (
    Operation, ReplyKind, Stage, TransactionId,
)
from space_weather_monitor.notification_independent import IndependentKind
from space_weather_monitor.notification_ownership import (
    BusBinding, NotificationOwnership, OwnerEvidence, OwnerStatus,
)
from space_weather_monitor.notification_persistence import (
    DurableStateStore, ExposureJournal, ExposureRecord, Phase,
)
from space_weather_monitor.notification_reconciliation import Outcome, OutcomeKind
from space_weather_monitor.notification_signal_ingress import NotificationSignalIngress
from space_weather_monitor.notification_state_transitions import NotificationStateTransitions
from space_weather_monitor.notification_transport import (
    DBUS_PATH, DBUS_SERVICE, INTERFACE, PATH, SERVICE,
)
from space_weather_monitor.notification_async_transport import NotificationRequest


class StateTransitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.json"
        self.store = DurableStateStore(self.path)
        self.assertTrue(self.store.commit(state_for()).committed)
        self.journal = ExposureJournal(self.store, "session")
        self.compose()

    def compose(self):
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
        self.raw = Driver(self.conn)
        self.transitions = NotificationStateTransitions(
            self.journal, self.ledger, self.ingress, self.binding, self.conn,
            self.raw, clock=self.clock)
        self.seq = 0

    def request(self, **kwargs):
        self.seq += 1
        args = dict(identity=TransactionId("session", self.seq), operation=Operation.PUBLISH,
                    origin="production", kind="kp_notification", admitted_at=self.clock(),
                    config_revision=1, snapshot_generation=1, title="Kp alert",
                    episode=self.channel["episode"], kp_class=6)
        args.update(kwargs)
        return NotificationRequest(**args)

    @property
    def channel(self):
        return self.journal.state["channels"]["notification"]

    def persisted(self):
        return self.store.load().state["channels"]["notification"]

    def existing(self, *, operation=Operation.PUBLISH, **kwargs):
        slot = self.transitions.slot
        args = dict(operation=operation, origin="control" if operation is Operation.CLOSE else "production",
                    notification_id=slot.notification_id, expected_owner=slot.owner,
                    owner_epoch=slot.owner_epoch, slot_generation=slot.generation,
                    episode=slot.episode)
        args.update(kwargs)
        return self.request(**args)

    def independent(self, manual=False):
        return self.request(origin="manual" if manual else "production",
                            kind="test" if manual else "official_alert",
                            official_key="" if manual else "alert-key",
                            episode=None, kp_class=None)

    def launch(self, req=None):
        req = req or self.request()
        self.assertTrue(self.transitions.submit(req))
        self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.CONNECT)
        self.raw.reply()
        self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.OWNER_BEFORE)
        return req

    def mutate(self, req=None):
        req = self.launch(req)
        self.raw.reply(":1.42")
        self.assertEqual(self.transitions.pump(), ())
        self.assertIs(self.raw.calls[-1][0], Stage.MUTATE)
        return req

    def finish(self, ident=92, owner=":1.42"):
        self.raw.reply(ident)
        self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.OWNER_AFTER)
        self.raw.reply(owner)
        return self.transitions.pump()

    def close(self, ident=92, reason=2, sender=":1.42"):
        evidence = self.ingress.notification_closed(
            self.close_ticket, self.conn, sender, PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (ident, reason)))
        return self.transitions.signal(evidence) if evidence is not None else None

    def change(self, old=":1.42", new=":1.50"):
        evidence = self.ingress.owner_changed(
            self.owner_ticket, self.conn, DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE,
            "NameOwnerChanged", Variant("(sss)", (SERVICE, old, new)))
        self.assertTrue(self.transitions.control(evidence))

    def adopt(self, kp_class=6):
        self.mutate(self.request(kp_class=kp_class))
        out, = self.finish()
        self.assertIs(out.kind, OutcomeKind.ADOPTED)
        return out.slot

    def recognition(self, **kwargs):
        state = self.journal.state
        state["channels"]["notification"].update(kwargs)
        return self.transitions.persist_recognition(state, revision=self.journal.revision)

    def rearm(self):
        self.assertTrue(self.recognition(active=False).committed)
        self.assertTrue(self.recognition(
            episode=self.channel["episode"] + 1, active=True, highest_notified_class=None,
            acknowledged=False, last_escalation_attempt_class=None,
            delivery_uncertain_episode=None).committed)

    def test_adoption_persists_class_and_live_exposure(self):
        self.adopt()
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertEqual(self.journal.exposure, ExposureRecord(1, Phase.LIVE))
        self.assertFalse(self.channel["acknowledged"])

    def test_ack_and_retirement_one_commit(self):
        self.adopt()
        with patch.object(self.store, "commit", wraps=self.store.commit) as commit:
            out = self.close()
        self.assertTrue(out.dismissal_candidate)
        self.assertEqual(commit.call_count, 1)
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertIsNone(self.journal.exposure)
        self.assertIsNone(self.transitions.slot)

    def test_same_or_lower_class_after_ack_suppressed_higher_allowed(self):
        self.adopt()
        self.close()
        self.assertFalse(self.transitions.submit(self.request(kp_class=6)))
        self.assertFalse(self.transitions.submit(self.request(kp_class=5)))
        self.mutate(self.request(kp_class=7))
        self.finish(93)
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertEqual(self.persisted()["highest_notified_class"], 7)

    def test_lower_replacement_does_not_regress_highest(self):
        self.adopt(7)
        self.mutate(self.existing(kp_class=5))
        out, = self.finish()
        self.assertIs(out.kind, OutcomeKind.REPLACED)
        self.assertEqual(self.persisted()["highest_notified_class"], 7)

    def test_expiration_no_ack(self):
        self.adopt()
        self.close(reason=1)
        self.assertIsNone(self.journal.exposure)
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)

    def test_application_close_signal_no_ack(self):
        self.adopt()
        self.close(reason=3)
        self.assertIsNone(self.journal.exposure)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_early_dismissal_compound_class_ack_and_retirement(self):
        self.mutate()
        self.assertIsNone(self.close())
        out, = self.finish()
        self.assertIs(out.kind, OutcomeKind.CLOSED)
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertIsNone(self.journal.exposure)
        self.assertIsNone(self.transitions.slot)

    def test_early_expiration_no_ack(self):
        self.mutate()
        self.close(reason=1)
        self.finish()
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertIsNone(self.journal.exposure)

    def test_unknown_close_marks_only_current_episode_uncertainty(self):
        self.adopt()
        self.close(reason=4)
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertEqual(self.persisted()["delivery_uncertain_episode"], 1)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_retiring_episode_dismissal_no_new_ack(self):
        self.adopt()
        self.rearm()
        self.close()
        self.assertEqual(self.persisted()["episode"], 2)
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertIsNone(self.persisted()["highest_notified_class"])
        self.assertIsNone(self.journal.exposure)

    def test_inactive_current_episode_dismissal_no_ack(self):
        self.adopt()
        self.recognition(active=False)
        self.close()
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertIsNone(self.journal.exposure)

    def test_pre_send_replacement_closure_does_not_restore_old_slot(self):
        self.adopt()
        self.launch(self.existing(kp_class=7))
        self.close()
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertEqual(self.journal.exposure.phase, Phase.PENDING)
        self.raw.reply(":1.42")
        self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.OWNER_BEFORE)
        self.assertIsNone(self.journal.exposure)
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertIsNone(self.transitions.slot)

    def test_pre_send_expiration_does_not_restore_old_slot(self):
        self.adopt()
        self.launch(self.existing())
        self.close(reason=1)
        self.raw.reply(":1.42")
        self.transitions.pump()
        self.assertIsNone(self.journal.exposure)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_inflight_replacement_closure_uncertain_no_ack(self):
        self.adopt()
        self.mutate(self.existing(kp_class=7))
        self.close()
        self.finish()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_owner_change_before_send_never_restores_live_authority(self):
        self.adopt()
        self.launch(self.existing())
        self.change()
        self.raw.reply(":1.50")
        self.transitions.pump()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertFalse(self.transitions.submit(self.request()))

    def test_owner_change_idle_is_not_delivery_failure(self):
        self.adopt()
        self.change()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertFalse(self.transitions.submit(self.request()))

    def test_pre_send_failure_does_not_claim_class(self):
        self.launch()
        self.raw.reply(None, ReplyKind.ERROR)
        self.transitions.pump()
        self.assertIsNone(self.journal.exposure)
        self.assertIsNone(self.persisted()["highest_notified_class"])

    def test_ambiguous_escalation_preserves_prior_class_and_attempt(self):
        self.adopt()
        self.recognition(last_escalation_attempt_class=7)
        self.mutate(self.existing(kp_class=7))
        self.raw.reply(None, ReplyKind.ERROR)
        self.transitions.pump()
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertEqual(self.persisted()["last_escalation_attempt_class"], 7)
        self.assertEqual(self.persisted()["delivery_uncertain_episode"], 1)

    def test_failed_higher_publication_after_ack_retains_ack(self):
        self.adopt()
        self.close()
        self.recognition(last_escalation_attempt_class=7)
        self.mutate(self.request(kp_class=7))
        self.raw.reply(None, ReplyKind.ERROR)
        self.transitions.pump()
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)

    def test_rearm_inflight_never_updates_new_episode(self):
        self.mutate()
        self.rearm()
        self.finish()
        self.assertEqual(self.journal.exposure, ExposureRecord(1, Phase.UNRESOLVED))
        self.assertIsNone(self.persisted()["highest_notified_class"])
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])

    def test_explicit_close_requires_signal_and_has_no_ack(self):
        self.adopt()
        self.mutate(self.existing(operation=Operation.CLOSE, kind="kp_retirement"))
        self.close()
        out, = self.finish(None)
        self.assertIs(out.kind, OutcomeKind.CLOSED)
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertIsNone(self.journal.exposure)

    def test_close_reply_alone_keeps_fence(self):
        self.adopt()
        self.mutate(self.existing(operation=Operation.CLOSE, kind="kp_retirement"))
        self.finish(None)
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_cleanup_recovery_old_episode_no_class_or_ack(self):
        self.mutate()
        self.rearm()
        self.finish()
        self.assertIsNotNone(self.transitions.begin_cleanup())
        self.seq += 1
        self.assertTrue(self.transitions.queue_cleanup(TransactionId("session", self.seq)).accepted)
        self.transitions.pump()
        self.raw.reply()
        self.transitions.pump()
        self.raw.reply(":1.42")
        self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.MUTATE)
        self.close(reason=3)
        self.finish(None)
        out = self.transitions.resolve_cleanup()
        self.assertIs(out.kind, OutcomeKind.RECOVERED)
        self.assertIsNone(self.journal.exposure)
        self.assertIsNone(self.persisted()["highest_notified_class"])
        self.assertFalse(self.persisted()["acknowledged"])

    def test_independent_official_manual_and_closure_do_not_change_kp(self):
        self.adopt()
        state = self.journal.state
        for manual, ident in ((False, 101), (True, 102)):
            self.mutate(self.independent(manual))
            out, = self.finish(ident)
            self.assertIs(out.kind, IndependentKind.PUBLISHED)
            self.close(ident)
            self.assertEqual(self.journal.state, state)

    def test_independent_collision_only_invalidates_exposure(self):
        self.adopt()
        self.mutate(self.independent())
        out, = self.finish(92)
        self.assertIs(out.kind, IndependentKind.COLLISION)
        self.assertTrue(self.transitions.shared_fenced)
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_independent_deferred_genuine_dismissal(self):
        self.adopt()
        self.mutate(self.independent())
        self.assertIsNone(self.close())
        outcomes = self.finish(101)
        self.assertEqual(len(outcomes), 2)
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertIsNone(self.journal.exposure)

    def test_independent_unknown_identity_not_kp_failure(self):
        self.adopt()
        self.mutate(self.independent())
        self.raw.reply(None, ReplyKind.ERROR)
        self.transitions.pump()
        self.assertTrue(self.transitions.shared_fenced)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertFalse(self.transitions.submit(self.existing()))

    def test_forged_outcome_cannot_be_submitted_or_consumed(self):
        out = Outcome(None, OutcomeKind.CLOSED)
        self.assertFalse(self.transitions.submit(out))
        with self.assertRaises(ValueError):
            self.transitions.signal(out)
        self.assertIsNone(self.persisted()["highest_notified_class"])

    def test_foreign_and_stale_request_rejected(self):
        self.assertFalse(self.transitions.submit(self.request(identity=TransactionId("foreign", 1))))
        req = self.mutate()
        self.finish()
        self.assertFalse(self.transitions.submit(req))
        self.assertFalse(self.transitions.submit(self.existing(slot_generation=99)))

    def test_duplicate_close_and_callback_inert(self):
        self.adopt()
        self.close()
        revision = self.journal.revision
        self.raw.reply(":1.42")
        self.transitions.pump()
        self.close()
        self.assertEqual(self.journal.revision, revision)

    def test_ack_save_failure_retains_memory_and_restart_fence(self):
        self.adopt()
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.close()
        self.assertTrue(self.channel["acknowledged"])
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertTrue(self.journal.dirty)
        restored = ExposureJournal(DurableStateStore(self.path), "restart")
        self.assertEqual(restored.exposure.phase, Phase.UNRESOLVED)
        self.assertFalse(self.transitions.submit(self.request(kp_class=7)))
        calls = len(self.raw.calls)
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertEqual(len(self.raw.calls), calls)
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertIsNone(self.journal.exposure)

    def test_early_ack_save_failure_keeps_disk_pending(self):
        self.mutate()
        self.close()
        self.raw.reply(92)
        self.transitions.pump()
        self.raw.reply(":1.42")
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.transitions.pump()
        self.assertEqual(self.channel["highest_notified_class"], 6)
        self.assertTrue(self.channel["acknowledged"])
        self.assertIsNone(self.persisted()["highest_notified_class"])
        self.assertTrue(self.journal.dirty)
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertTrue(self.persisted()["acknowledged"])

    def test_adoption_save_failure_keeps_disk_pending(self):
        self.mutate()
        self.raw.reply(92)
        self.transitions.pump()
        self.raw.reply(":1.42")
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.transitions.pump()
        self.assertTrue(self.journal.dirty)
        self.assertEqual(self.channel["highest_notified_class"], 6)
        self.assertIsNone(self.persisted()["highest_notified_class"])
        self.assertFalse(self.transitions.submit(self.existing()))
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertEqual(self.persisted()["highest_notified_class"], 6)

    def test_admission_persistence_failure_no_wire(self):
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.assertFalse(self.transitions.submit(self.request()))
        self.transitions.pump()
        self.assertEqual(self.raw.calls, [])
        self.assertTrue(self.journal.dirty)
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.transitions.pump()
        self.assertEqual(self.raw.calls, [])

    def cleanup_one(self, ident, *, signal=True):
        self.seq += 1
        self.assertTrue(self.transitions.queue_cleanup(TransactionId("session", self.seq)).accepted)
        self.transitions.pump()
        self.raw.reply()
        self.transitions.pump()
        self.raw.reply(":1.42")
        self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.MUTATE)
        self.assertEqual(self.raw.calls[-1][1].notification_id, ident)
        if signal:
            self.close(ident, reason=3)
        self.finish(None)

    def test_same_episode_replacement_cleanup_requires_both_retirements(self):
        self.adopt()
        self.mutate(self.existing(kp_class=7))
        self.raw.reply(101)
        self.transitions.pump()
        self.assertEqual(self.persisted()["delivery_uncertain_episode"], 1)
        authority = self.transitions.begin_cleanup()
        self.assertEqual(tuple(t.notification_id for t in authority.targets), (92, 101))
        self.cleanup_one(92)
        self.assertIsNone(self.transitions.resolve_cleanup())
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.cleanup_one(101)
        self.assertIs(self.transitions.resolve_cleanup().kind, OutcomeKind.RECOVERED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertIsNone(self.journal.exposure)
        self.assertIsNone(self.transitions.resolve_cleanup())

    def test_cleanup_method_reply_without_signal_not_release(self):
        self.mutate()
        self.rearm()
        self.finish()
        self.assertIsNotNone(self.transitions.begin_cleanup())
        self.cleanup_one(92, signal=False)
        self.assertIsNone(self.transitions.resolve_cleanup())
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)

    def test_passive_close_recovery_clears_matching_uncertainty(self):
        self.adopt()
        self.mutate(self.existing(operation=Operation.CLOSE, kind="kp_retirement"))
        self.finish(None)
        self.assertEqual(self.persisted()["delivery_uncertain_episode"], 1)
        self.assertIsNotNone(self.transitions.begin_cleanup())
        self.close(reason=3)
        self.assertIs(self.transitions.resolve_cleanup().kind, OutcomeKind.RECOVERED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertFalse(self.persisted()["acknowledged"])

    def test_recovered_save_failure_keeps_disk_fence(self):
        self.adopt()
        self.mutate(self.existing(operation=Operation.CLOSE, kind="kp_retirement"))
        self.finish(None)
        self.transitions.begin_cleanup()
        self.close(reason=3)
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.transitions.resolve_cleanup()
        self.assertTrue(self.journal.dirty)
        self.assertIsNone(self.journal.exposure)
        self.assertEqual(self.persisted()["delivery_uncertain_episode"], 1)
        self.assertFalse(self.transitions.submit(self.request()))
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])

    def test_restart_blocks_shared_mutation_without_inventing_episode_failure(self):
        self.adopt()
        self.journal = ExposureJournal(DurableStateStore(self.path), "session")
        self.compose()
        self.assertTrue(self.transitions.restart_fenced)
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertFalse(self.transitions.submit(self.request()))
        self.assertFalse(self.transitions.submit(self.independent()))
        self.assertFalse(self.transitions.submit(self.independent(True)))
        self.assertIsNone(self.transitions.begin_cleanup())
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.rearm()
        self.assertTrue(self.transitions.restart_fenced)
        self.assertFalse(self.transitions.submit(self.request()))
        self.assertEqual(self.raw.calls, [])

    def test_copy_of_ingress_signal_cannot_acknowledge(self):
        self.adopt()
        event = self.ingress.notification_closed(
            self.close_ticket, self.conn, ":1.42", PATH, INTERFACE,
            "NotificationClosed", Variant("(uu)", (92, 2)))
        self.assertIsNone(self.transitions.signal(replace(event)))
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertIsNotNone(self.transitions.signal(event))
        self.assertTrue(self.persisted()["acknowledged"])

    def test_stale_prior_slot_close_cannot_retire_new_slot(self):
        self.adopt()
        self.close(reason=1)
        self.mutate(self.request(kp_class=7))
        self.finish(93)
        self.assertIsNone(self.close(92))
        self.assertEqual(self.transitions.slot.notification_id, 93)
        self.assertFalse(self.persisted()["acknowledged"])

    def test_independent_owner_query_failure_loses_continuity_not_kp_delivery(self):
        self.adopt()
        self.mutate(self.independent())
        self.raw.reply(101)
        self.transitions.pump()
        self.raw.reply(None, ReplyKind.ERROR)
        self.transitions.pump()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertFalse(self.persisted()["acknowledged"])

    def test_known_distinct_independent_timeout_preserves_qualified_kp(self):
        self.adopt()
        self.mutate(self.independent())
        self.clock.now += 5
        self.raw.reply(101)
        self.transitions.pump()
        self.assertEqual(self.journal.exposure.phase, Phase.LIVE)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertFalse(self.persisted()["acknowledged"])
        self.close()
        self.assertTrue(self.persisted()["acknowledged"])

    def test_rejected_envelope_never_replayed_after_persistence_retry(self):
        req = self.request()
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.assertFalse(self.transitions.submit(req))
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertFalse(self.transitions.submit(req))
        self.assertEqual(self.raw.calls, [])

    def test_owner_handover_after_mutation_never_claims_delivery(self):
        self.mutate()
        self.change()
        self.finish(92, owner=":1.50")
        self.assertIsNone(self.persisted()["highest_notified_class"])
        self.assertEqual(self.persisted()["delivery_uncertain_episode"], 1)
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.transitions.begin_cleanup())

    def test_expired_queued_replacement_releases_only_pending_fence(self):
        self.adopt()
        self.assertTrue(self.transitions.submit(self.existing()))
        calls = len(self.raw.calls)
        self.clock.now += 60
        self.transitions.pump()
        self.assertEqual(self.journal.exposure.phase, Phase.LIVE)
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertEqual(len(self.raw.calls), calls)

    def test_expired_owner_lookup_preserves_unresolved_prior_exposure(self):
        self.adopt()
        self.launch(self.existing())
        self.clock.now += 60
        self.transitions.pump()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.persisted()["delivery_uncertain_episode"])
        self.assertEqual(self.persisted()["highest_notified_class"], 6)
        self.assertIs(self.raw.calls[-1][0], Stage.OWNER_BEFORE)

    def test_failed_pre_send_dismissal_save_cannot_revive_slot(self):
        self.adopt()
        self.launch(self.existing(kp_class=7))
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.close()
            self.assertTrue(self.journal.dirty)
            self.assertTrue(self.channel["acknowledged"])
            self.raw.reply(":1.42")
            self.transitions.pump()
        self.assertIs(self.raw.calls[-1][0], Stage.OWNER_BEFORE)
        self.assertIsNone(self.journal.exposure)
        self.assertTrue(self.journal.dirty)
        self.assertTrue(self.transitions.retry_persistence().committed)
        self.assertTrue(self.persisted()["acknowledged"])
        self.assertIsNone(self.transitions.slot)

    def test_independent_deferred_old_episode_retirement_no_ack(self):
        self.adopt()
        self.mutate(self.independent())
        self.close()
        self.rearm()
        self.finish(101)
        # C2 may withhold old-epoch closure authority; neither result may
        # grant ACK or delivery history to the new episode.
        self.assertEqual(self.persisted()["episode"], 2)
        self.assertFalse(self.persisted()["acknowledged"])
        self.assertIsNone(self.persisted()["highest_notified_class"])

    def test_recognition_retry_does_not_replay_ack(self):
        self.adopt()
        stale, revision = self.journal.state, self.journal.revision
        self.close()
        from space_weather_monitor.notification_persistence import PersistenceError
        with self.assertRaises(PersistenceError):
            self.transitions.persist_recognition(stale, revision=revision)
        self.assertTrue(self.persisted()["acknowledged"])


if __name__ == "__main__":
    unittest.main()
