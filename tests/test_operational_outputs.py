"""KPA-05B1 isolated composition; no operational bus, audio or state."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

from test_notification_live_adapter import Gio, Bus, FakeContext, Variant
from test_notification_reconciliation import Clock
from test_notification_persistence import state_for
from test_alert_engine import snapshot
from space_weather_monitor.config import DEFAULT_CONFIG
from space_weather_monitor.models import AlertEvent, OfficialAlert
from space_weather_monitor.notification_live_adapter import NotificationLiveAdapter
from space_weather_monitor.notification_persistence import DurableStateStore, ExposureJournal, SaveResult, SaveStatus
from space_weather_monitor.output_dispatcher import Outcome, Status
from space_weather_monitor.operational_outputs import OperationalOutputs
from space_weather_monitor.notification_transport import PATH, INTERFACE

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


class CompositionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = DurableStateStore(Path(tmp.name) / "state.json")
        self.assertTrue(self.store.commit(state_for(0, active=False)).committed)
        self.journal = ExposureJournal(self.store, "session")
        self.clock = Clock()
        self.gio, self.bus, self.context = Gio(), Bus(), FakeContext()
        glib = SimpleNamespace(
            MainContext=SimpleNamespace(get_thread_default=lambda: self.context,
                                        default=lambda: self.context),
            Variant=Variant, VariantType=SimpleNamespace(new=lambda s: s),
        )
        self.config = deepcopy(DEFAULT_CONFIG)
        self.config.update(speech_enabled=True, speech_threshold=5, notification_threshold=5,
                           sound_enabled=False, quiet_hours_enabled=False,
                           official_message_speech=True, repeat_minutes=0)
        self.audio_calls = []
        self.release = Event()
        self.release.set()
        self.addCleanup(self.release.set)

        def execute(request, cancel, deadline):
            self.audio_calls.append(request)
            while not self.release.wait(.005):
                if cancel.is_set():
                    return Outcome(Status.CANCELLED, True, "cancelled")
            return Outcome(Status.COMPLETED, True)

        def factory(journal, **kwargs):
            self.adapter = NotificationLiveAdapter(
                journal, "unix:path=/fake", gio=self.gio, glib=glib,
                clock=self.clock, **kwargs)
            return self.adapter

        self.outputs = OperationalOutputs(self.journal, self.config, execute,
                                          notification_factory=factory,
                                          clock=self.clock, wall_clock=lambda: NOW)
        self.addCleanup(self.cleanup)
        self.outputs.start()

    def cleanup(self):
        self.release.set()
        self.outputs.begin_shutdown()
        # Fake wire callbacks are intentionally not fabricated at teardown.
        self.clock.now += 6
        self.outputs.pump()

    def ready(self):
        self.outputs.pump()
        self.gio.acquisitions[-1][-2](None, self.bus, None)
        self.outputs.pump()
        self.bus.reply()
        self.outputs.pump()
        self.bus.reply()
        self.outputs.pump()
        self.bus.reply("(s)", (":1.42",))
        self.assertTrue(self.adapter.ready)
        self._consumed = len(self.bus.calls)

    def recognize(self, kp=6, alerts=()):
        return self.outputs.recognize(snapshot(kp, list(alerts)), now=NOW)

    def submit(self, kp=6, alerts=()):
        batch = self.recognize(kp, alerts)
        self.outputs.admit(batch)
        return batch

    def wait_audio(self, count=1):
        end = time.monotonic() + 1
        while time.monotonic() < end:
            self.outputs.pump()
            if len(self.audio_calls) >= count:
                return
            time.sleep(.002)
        self.fail("audio execution not reached")

    def pending_call(self, method=None):
        for _ in range(15):
            if len(self.bus.calls) > self._consumed:
                break
            self.outputs.pump()
        self.assertEqual(len(self.bus.calls), self._consumed + 1)
        self._consumed += 1
        call = self.bus.calls[-1]
        if method is not None:
            self.assertEqual(call[3], method)
        return call

    def drive(self, ident=42):
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        method = self.pending_call()[3]
        self.assertIn(method, ("Notify", "CloseNotification"))
        if method == "CloseNotification":
            self.bus.signal(2, ":1.42", PATH, INTERFACE, "NotificationClosed",
                            "(uu)", (ident, 3))
            self.bus.reply()
        else:
            self.bus.reply("(u)", (ident,))
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.outputs.pump()
        return method

    def alerts(self, count):
        return [OfficialAlert("K05A", NOW + timedelta(minutes=i+1),
                              "ALERT: test", "body", "G1")
                for i in reversed(range(count))]

    def test_combined_kp_speaks_digits_but_preserves_notification(self):
        batch = self.recognize(4.67)
        audio, = batch.audio
        notification, = batch.notifications
        self.assertEqual(audio.kind, "kp_combined")
        self.assertIn("Planetary Kp is 4.67 (Kp class 5)", notification.body)
        self.assertEqual(audio.body, notification.body)
        self.assertEqual(audio.steps[0].text,
                         f"{audio.title}. {audio.body}".replace("4.67", "four point six seven"))

    def test_speech_only_kp_preserves_zeroes_and_source(self):
        for value, spoken in (("6.00", "six point zero zero"), ("5.03", "five point zero three"),
                              ("7.30", "seven point three zero"), ("0.33", "zero point three three")):
            with self.subTest(value=value):
                event = AlertEvent("kp_speech", "Test", f"Planetary Kp is {value} from v4.67.",
                                   allow_notification=False, allow_speech=True)
                _, audio = self.outputs._freeze(event, NOW, self.outputs.state)
                self.assertEqual(audio.steps[0].text, f"Test. Planetary Kp is {spoken} from v4.67.")

    def test_official_speech_keeps_original_numbers(self):
        event = AlertEvent("official_alert", "NOAA", "Planetary Kp is 4.67.", allow_speech=True,
                           metadata={"key": "test"})
        _, audio = self.outputs._freeze(event, NOW, self.outputs.state)
        self.assertEqual(audio.steps[0].text, "NOAA. Planetary Kp is 4.67.")

    def test_recognition_persists_before_admission_without_ready_bus(self):
        batch = self.recognize()
        self.assertTrue(batch.committed)
        self.assertEqual(self.store.load().state["channels"]["notification"]["episode"], 1)
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertEqual(self.audio_calls, [])
        self.outputs.admit(batch)
        self.wait_audio()
        self.assertEqual(self.outputs.notification_waiting, 1)
        self.assertFalse(self.adapter.ready)
        self.assertFalse(self.outputs.admit(batch))

    def test_save_failure_no_replay_on_later_recognition(self):
        with patch.object(self.store, "commit",
                          return_value=SaveResult(SaveStatus.FAILED, "test disk failure")):
            batch = self.recognize()
        self.assertFalse(batch.committed)
        self.outputs.admit(batch)
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertEqual(self.audio_calls, [])
        self.assertTrue(self.journal.dirty)
        self.assertTrue(self.recognize().committed)
        self.assertEqual(self.outputs.notification_waiting, 0)

    def test_fifo_capacity_and_immutable_official_identity(self):
        self.recognize(3)
        batch = self.submit(3, self.alerts(18))
        self.assertEqual(self.outputs.notification_waiting, 16)
        saturated = [r for r in self.outputs.results if r.lane == "notification"
                     and r.status == "saturated"]
        self.assertEqual(len(saturated), 2)
        self.assertEqual(len({r.sequence for r in saturated}), 2)
        self.assertEqual(self.outputs.notification_high_water, 16)
        self.assertFalse(self.outputs.admit(batch))

    def test_service_absent_terminal_is_reported(self):
        self.ready()
        self.submit()
        self.pending_call("GetNameOwner")
        error = RuntimeError("absent")
        error.remote = "org.freedesktop.DBus.Error.NameHasNoOwner"
        self.bus.reply(error=error)
        self.outputs.pump()
        results = [r for r in self.outputs.results if r.lane == "notification"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, "failed")
        self.assertIsNone(self.journal.exposure)
        self.assertTrue(self.outputs.failures)

    def test_slot_binding_resolved_only_after_prior_publication(self):
        self.ready()
        self.submit()
        self.drive()
        self.assertEqual(self.adapter.slot.notification_id, 42)
        self.submit(7)
        self.drive()
        calls = [c for c in self.bus.calls if c[3] == "Notify"]
        self.assertEqual([c[4].unpack()[1] for c in calls], [0, 42])

    def test_pending_config_disable_is_terminal_even_after_reenable(self):
        self.submit()
        self.outputs.update_config(dict(self.config, notifications_enabled=False))
        self.outputs.update_config(self.config)
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertTrue(any(r.lane == "notification" and r.status == "suppressed"
                            for r in self.outputs.results))

    def test_wait_deadline_expires_even_when_not_ready(self):
        self.submit()
        self.clock.now += 60
        self.outputs.pump()
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertTrue(any(r.status == "expired" and r.lane == "notification"
                            for r in self.outputs.results))

    def test_audio_block_does_not_block_notification(self):
        self.ready()
        self.release.clear()
        self.submit()
        self.wait_audio()
        self.drive()
        self.assertEqual(self.adapter.slot.notification_id, 42)
        self.assertFalse(self.release.is_set())

    def test_manual_bypass_no_state_change(self):
        self.ready()
        before = self.journal.state
        self.outputs.update_config(dict(self.config, notifications_enabled=False))
        identity = self.outputs.manual("notification")
        self.drive()
        self.assertEqual(self.outputs.results[-1].identity, identity)
        self.assertEqual(self.journal.state, before)
        self.assertIsNone(self.adapter.slot)

    def test_policy_revalidation_before_wire_mutation(self):
        self.ready()
        self.submit()
        self.pending_call("GetNameOwner")
        self.outputs.update_config(dict(self.config, notifications_enabled=False))
        self.outputs.update_config(self.config)
        self.bus.reply("(s)", (":1.42",))
        self.outputs.pump()
        self.assertFalse(any(c[3] == "Notify" for c in self.bus.calls))
        self.assertIsNone(self.journal.exposure)
        results = [r for r in self.outputs.results if r.lane == "notification"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, "suppressed")
        self.assertEqual(results[0].identity.session, "session")

    def test_manual_speech_preserves_state_and_frozen_rate(self):
        before = self.journal.state
        self.outputs.update_config(dict(self.config, speech_enabled=False, speech_rate=17))
        identity = self.outputs.manual("speech")
        self.outputs.update_config(dict(self.config, speech_enabled=False, speech_rate=-20))
        self.wait_audio()
        self.assertEqual(self.audio_calls[0].identity, identity)
        self.assertEqual(self.audio_calls[0].step.rate, 17)
        self.assertEqual(self.audio_calls[0].event.origin, "manual")
        self.assertEqual(self.journal.state, before)

    def test_quiet_speech_and_notification_do_not_suppress_critical_tone(self):
        # The test wall-clock is UTC midnight, inside the full-day boundary.
        self.outputs.update_config(dict(self.config, quiet_hours_enabled=True,
            quiet_hours_start="00:00", quiet_hours_end="23:59",
            quiet_suppresses_notifications=True, quiet_suppresses_speech=True,
            sound_enabled=True))
        self.submit()
        self.wait_audio()
        self.assertEqual(self.audio_calls[0].step.channel.value, "tone")
        self.assertTrue(any(r.lane == "speech" and r.status == "suppressed"
                            for r in self.outputs.results))
        self.assertEqual(self.outputs.notification_waiting, 0)

    def test_original_notification_event_identity_survives_control_priority(self):
        self.ready()
        self.submit()
        self.drive()
        state = self.journal.state
        state["channels"]["notification"]["active"] = False
        self.outputs.persist_recognition(state, revision=self.journal.revision)
        self.outputs.manual("notification")
        self.assertEqual(self.drive(), "CloseNotification")
        self.assertEqual(self.drive(43), "Notify")
        results = [r for r in self.outputs.results if r.lane == "notification"]
        self.assertEqual([r.sequence for r in results], [1, 3, 2])
        self.assertEqual([r.wire.identity.sequence for r in results], [1, 2, 3])

    def test_fifo_official_order_and_frozen_payload(self):
        self.ready()
        self.recognize(3)
        alerts = self.alerts(3)
        batch = self.recognize(3, alerts)
        self.assertEqual([r.official_key for r in batch.notifications],
                         [a.key for a in reversed(alerts)])
        self.outputs.admit(batch)
        for ident in (41, 42, 43):
            self.assertEqual(self.drive(ident), "Notify")
        results = [r for r in self.outputs.results if r.lane == "notification"]
        self.assertEqual([r.sequence for r in results], [1, 2, 3])
        self.assertEqual([r.wire.returned_id for r in results], [41, 42, 43])

    def test_superseded_plan_cannot_replay_after_control_transition(self):
        plan = self.recognize()
        self.outputs.update_config(dict(self.config, notifications_enabled=False))
        self.outputs.update_config(self.config)
        self.assertFalse(self.outputs.admit(plan))
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertTrue(any(r.status == "cancelled" for r in self.outputs.results))

    def test_retirement_waits_for_durable_recognition(self):
        self.ready()
        self.submit()
        self.drive()
        state = self.journal.state
        state["channels"]["notification"]["active"] = False
        with patch.object(self.store, "commit",
                          return_value=SaveResult(SaveStatus.FAILED, "test disk failure")):
            result = self.outputs.persist_recognition(state, revision=self.journal.revision)
        self.assertFalse(result.committed)
        call_count = len(self.bus.calls)
        for _ in range(8):
            self.outputs.pump()
        self.assertEqual(len(self.bus.calls), call_count)
        self.assertTrue(self.outputs.persist_recognition(
            self.journal.state, revision=self.journal.revision).committed)
        self.assertEqual(self.drive(), "CloseNotification")
        self.assertIsNone(self.journal.exposure)

    def test_stopped_with_incomplete_retirement_is_not_shutdown_complete(self):
        self.outputs.pump()
        self.outputs.begin_shutdown()
        self.clock.now += 6
        self.outputs.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertTrue(self.outputs.shutdown_overrun)
        self.assertFalse(self.outputs.shutdown_complete)

    def quiet_audio(self):
        self.outputs.update_config(dict(self.config, speech_enabled=False, sound_enabled=False))

    def finish_adapter(self):
        # Drive only the known lifecycle requests, never synthesize wire success.
        for _ in range(20):
            self.outputs.pump()
            if len(self.bus.calls) > self._consumed:
                self._consumed += 1
                self.assertEqual(self.bus.calls[-1][3], "RemoveMatch")
                self.bus.reply()
            if self.bus.closes and not self.bus.closed:
                self.bus.finish_close()
            if self.adapter.stopped:
                return
        self.fail("adapter did not retire")

    def test_normal_shutdown_closes_active_kp_popup_before_disconnect(self):
        self.ready()
        self.quiet_audio()
        self.submit()
        self.drive()
        self.outputs.manual("notification")
        self.outputs.begin_shutdown()
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertEqual(self.drive(), "CloseNotification")
        self.assertIsNone(self.journal.exposure)
        self.assertFalse(self.journal.state["channels"]["notification"]["acknowledged"])
        self.finish_adapter()
        self.assertTrue(self.outputs.shutdown_complete)
        self.assertFalse(self.outputs.shutdown_overrun)
        self.assertEqual(len([c for c in self.bus.calls if c[3] == "Notify"]), 1)

    def test_shutdown_close_reply_without_signal_not_success(self):
        self.ready()
        self.quiet_audio()
        self.submit()
        self.drive()
        self.outputs.begin_shutdown()
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.pending_call("CloseNotification")
        self.bus.reply()
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.outputs.pump()
        self.assertEqual(self.journal.exposure.phase.value, "unresolved_exposure")
        self.clock.now += 3
        self.finish_adapter()
        self.assertFalse(self.outputs.shutdown_complete)
        self.assertEqual(len([c for c in self.bus.calls if c[3] == "CloseNotification"]), 1)

    def test_shutdown_cutoff_cancels_unfinished_close_without_fresh_budget(self):
        self.ready()
        self.quiet_audio()
        self.submit()
        self.drive()
        deadline = self.clock() + 5
        self.outputs.begin_shutdown(deadline=deadline)
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        call = self.pending_call("CloseNotification")
        self.clock.now += 3
        self.outputs.pump()
        self.assertTrue(call[-3].cancelled)
        self.assertFalse(self.outputs.shutdown_complete)
        self.clock.now += 2
        self.outputs.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertTrue(self.outputs.shutdown_overrun)
        self.assertEqual(self.journal.exposure.phase.value, "unresolved_exposure")
        self.assertFalse(self.outputs.shutdown_complete)

    def test_persistence_retry_does_not_replay_rejected_output(self):
        self.ready()
        with patch.object(self.store, "commit",
                          return_value=SaveResult(SaveStatus.FAILED, "disk failure")):
            self.submit()
        self.outputs.pump()
        self.clock.now += 4
        self.outputs.pump()
        self.assertTrue(self.journal.dirty)
        self.clock.now += 1
        self.outputs.pump()
        self.assertFalse(self.journal.dirty)
        self.assertEqual(self.outputs.notification_waiting, 0)
        self.assertEqual(self.audio_calls, [])
        self.assertFalse(any(c[3] == "Notify" for c in self.bus.calls))

    def test_recovery_passive_close_waits_for_exact_signal(self):
        self.ready()
        self.quiet_audio()
        self.submit()
        self.drive()
        state = self.journal.state
        state["channels"]["notification"]["active"] = False
        self.outputs.persist_recognition(state, revision=self.journal.revision)
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.pending_call("CloseNotification")
        self.bus.reply()
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.outputs.pump()
        self.assertEqual(self.journal.exposure.phase.value, "unresolved_exposure")
        self.outputs.manual("notification")
        self.bus.signal(2, ":1.99", PATH, INTERFACE, "NotificationClosed", "(uu)", (42, 3))
        self.outputs.pump()
        self.assertIsNotNone(self.journal.exposure)
        self.bus.signal(2, ":1.42", PATH, INTERFACE, "NotificationClosed", "(uu)", (42, 3))
        self.outputs.pump()
        self.assertIsNone(self.journal.exposure)
        self.assertEqual(self.drive(43), "Notify")
        self.assertEqual(len([c for c in self.bus.calls if c[3] == "CloseNotification"]), 1)

    def test_recovery_replacement_mismatch_closes_only_qualified_targets(self):
        self.ready()
        self.quiet_audio()
        self.submit()
        self.drive()
        self.submit(7)
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.pending_call("Notify")
        self.bus.reply("(u)", (43,))
        self.outputs.pump()
        self.assertEqual(self.journal.exposure.phase.value, "unresolved_exposure")
        self.outputs.manual("notification")
        self.assertEqual(self.drive(42), "CloseNotification")
        self.assertIsNotNone(self.journal.exposure)
        self.assertEqual(self.drive(43), "CloseNotification")
        self.assertIsNone(self.journal.exposure)
        state = self.journal.state["channels"]["notification"]
        self.assertEqual(state["highest_notified_class"], 6)
        self.assertFalse(state["acknowledged"])
        self.assertIsNone(state["delivery_uncertain_episode"])
        self.assertEqual(self.drive(44), "Notify")
        calls = [c for c in self.bus.calls if c[3] == "CloseNotification"]
        self.assertEqual([c[4].unpack() for c in calls], [(42,), (43,)])

    def test_shutdown_pre_send_publication_is_not_authorized(self):
        self.ready()
        self.quiet_audio()
        self.submit()
        self.pending_call("GetNameOwner")
        self.outputs.begin_shutdown()
        self.bus.reply("(s)", (":1.42",))
        self.outputs.pump()
        self.finish_adapter()
        self.assertFalse(any(c[3] == "Notify" for c in self.bus.calls))
        self.assertIsNone(self.journal.exposure)
        self.assertTrue(self.outputs.shutdown_complete)

    def test_shutdown_dirty_state_cannot_report_success(self):
        self.ready()
        self.quiet_audio()
        with patch.object(self.store, "commit",
                          return_value=SaveResult(SaveStatus.FAILED, "disk failure")):
            self.submit()
        self.outputs.begin_shutdown()
        self.finish_adapter()
        self.assertTrue(self.journal.dirty)
        self.assertFalse(self.outputs.shutdown_complete)

    def test_shutdown_independent_uncertain_publication_not_success(self):
        self.ready()
        self.quiet_audio()
        self.outputs.manual("notification")
        self.pending_call("GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.pending_call("Notify")
        self.outputs.begin_shutdown()
        self.clock.now += 3
        self.outputs.pump()
        self.bus.reply(error=RuntimeError("ambiguous"))
        self.outputs.pump()
        self.finish_adapter()
        self.assertIsNone(self.journal.exposure)
        self.assertTrue(self.adapter.external_uncertainty)
        self.assertFalse(self.outputs.shutdown_complete)

    def test_rearm_control_precedes_waiting_ordinary_work(self):
        self.ready()
        self.submit()
        self.drive()
        state = self.journal.state
        state["channels"]["notification"]["active"] = False
        self.outputs.persist_recognition(state, revision=self.journal.revision)
        self.outputs.manual("notification")
        self.assertEqual(self.drive(), "CloseNotification")
        self.assertIsNone(self.journal.exposure)
        self.assertEqual(self.drive(43), "Notify")


if __name__ == "__main__":
    unittest.main()
