"""Isolated owner-turn tests; no GTK windows, live D-Bus, audio or NOAA."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from space_weather_monitor.app import MonitorWindow, SpaceWeatherApplication
from space_weather_monitor.config import DEFAULT_CONFIG, default_state
from space_weather_monitor.notification_async_transport import TransactionId
from space_weather_monitor.operational_outputs import OutputResult
from test_checked_age_contract import NOW, application_window, snapshot


class GtkOutputIntegrationTests(TestCase):
    def window(self):
        w = application_window(accepted_at=NOW)
        w.outputs = SimpleNamespace(
            recognize=Mock(return_value=object()), admit=Mock(),
            state=default_state(), revision=9, persist_recognition=Mock(),
            update_config=Mock(), failures=(), results=(),
            start=Mock(), pump=Mock(), begin_shutdown=Mock(),
            shutdown_complete=False, shutdown_overrun=False, manual=Mock(),
        )
        w.history = SimpleNamespace(append_snapshot=Mock())
        w._sync_output_health = Mock()
        w._collect_manual_results = Mock()
        w._manual_pending = {}
        w._manual_error_dialog = None
        w._show_manual_failure = Mock()
        w._output_timer_id = None
        w._shutdown_deadline = None
        w._shutdown_finished = False
        w._window_destroyed = False
        w._application_owner = SimpleNamespace(hold=Mock(), release=Mock(), quit=Mock(),
                                              _output_shutdown_passed=False)
        w._remove_source = Mock()
        w._finish_shutdown = Mock()
        w._schedule_output_timer = Mock()
        return w

    def test_snapshot_persist_render_history_admit_order(self):
        w = self.window()
        order = []
        w.outputs.recognize.side_effect = lambda s: order.append("recognize/persist") or "plan"
        w._render = Mock(side_effect=lambda *a: order.append("render"))
        w.history.append_snapshot.side_effect = lambda *a: order.append("history")
        w.outputs.admit.side_effect = lambda p: order.append("admit")
        with patch("space_weather_monitor.app.utc_now", return_value=NOW):
            MonitorWindow._apply_snapshot(w, snapshot())
        self.assertEqual(order, ["recognize/persist", "render", "history", "admit"])
        w.outputs.admit.assert_called_once_with("plan")

    def test_output_pump_survives_pause_and_preserves_timestamp(self):
        w = self.window()
        w._monitoring_paused = True
        self.assertTrue(MonitorWindow._output_tick(w))
        w.outputs.pump.assert_called_once_with()
        w._sync_output_health.assert_called_once_with()
        w._collect_manual_results.assert_called_once_with()
        self.assertEqual(w.last_check_completed_at_utc, NOW)
        w.outputs.recognize.assert_not_called()

    def test_output_timer_duplicate_safe(self):
        w = self.window()
        w._output_tick = Mock()
        with patch("space_weather_monitor.app.GLib.timeout_add", return_value=88) as timer:
            MonitorWindow._schedule_output_timer(w)
            MonitorWindow._schedule_output_timer(w)
        timer.assert_called_once_with(50, w._output_tick)
        self.assertEqual(w._output_timer_id, 88)

    def test_mute_writes_only_through_journal_revision(self):
        w = self.window()
        old = deepcopy(w.outputs.state)
        w.outputs.state = deepcopy(old)
        with patch("space_weather_monitor.app.utc_now", return_value=NOW):
            MonitorWindow._toggle_mute(w)
        state = w.outputs.persist_recognition.call_args.args[0]
        self.assertEqual(state["muted_until"], (NOW + timedelta(hours=1)).isoformat())
        self.assertEqual(w.outputs.persist_recognition.call_args.kwargs, {"revision": 9})
        self.assertEqual(old["muted_until"], None)

    def test_mute_label_is_read_only(self):
        w = self.window()
        w.outputs.state["muted_until"] = (NOW - timedelta(hours=1)).isoformat()
        w.landing_page_view.set_mute_label = Mock()
        with patch("space_weather_monitor.app.utc_now", return_value=NOW):
            MonitorWindow._update_mute_button(w)
        w.landing_page_view.set_mute_label.assert_called_once_with("Mute 1 hour")
        self.assertIsNotNone(w.outputs.state["muted_until"])
        w.outputs.persist_recognition.assert_not_called()

    def test_manual_identity_failure_before_first_snapshot(self):
        w = self.window()
        w.snapshot = None
        w._collect_manual_results = lambda: MonitorWindow._collect_manual_results(w)
        ident = TransactionId("test", 1)
        unrelated = TransactionId("test", 2)
        w.outputs.manual.return_value = ident
        MonitorWindow._submit_manual(w, "notification")
        self.assertEqual(w._manual_pending, {ident: "notification"})
        w.outputs.results = (
            OutputResult(unrelated, "notification", "failed", "unrelated", 0, 1),
            OutputResult(ident, "notification", "failed", "no owner", 0, 1),
        )
        MonitorWindow._collect_manual_results(w)
        MonitorWindow._collect_manual_results(w)
        w._show_manual_failure.assert_called_once_with("Notification test failed", "no owner")
        self.assertEqual(w._manual_pending, {})
        w.outputs.persist_recognition.assert_not_called()

    def test_normal_quit_defers_destroy_until_drain(self):
        w = self.window()
        w._prepare_shutdown = lambda: MonitorWindow._prepare_shutdown(w)
        w._output_timer_id = 9
        with patch("space_weather_monitor.app.monotonic", return_value=100):
            MonitorWindow.request_shutdown(w)
            MonitorWindow.request_shutdown(w)
        w.outputs.begin_shutdown.assert_called_once_with(deadline=105)
        w._application_owner.hold.assert_called_once_with()
        w._finish_shutdown.assert_not_called()
        self.assertEqual(w._shutdown_deadline, 105)
        w.outputs.shutdown_complete = True
        with patch("space_weather_monitor.app.monotonic", return_value=101):
            self.assertFalse(MonitorWindow._output_tick(w))
        w._finish_shutdown.assert_called_once_with(True)

    def test_shutdown_deadline_never_claims_success(self):
        w = self.window()
        w._closing = True
        w._shutdown_deadline = 105
        with patch("space_weather_monitor.app.monotonic", return_value=105):
            self.assertFalse(MonitorWindow._output_tick(w))
        w._finish_shutdown.assert_called_once_with(False)
        w._sync_output_health.assert_not_called()
        w._collect_manual_results.assert_not_called()

    def test_unqualified_run_rejected_before_gapplication_registration(self):
        app = SimpleNamespace(_output_factory=None)
        with patch("sys.stderr"):
            self.assertEqual(SpaceWeatherApplication.run(app, []), 2)

    def test_unexpected_destroy_keeps_application_held_and_no_reactivation(self):
        w = self.window()
        w._prepare_shutdown = lambda: MonitorWindow._prepare_shutdown(w)
        app = w._application_owner
        app.get_windows = Mock(return_value=[])
        with patch("space_weather_monitor.app.monotonic", return_value=100):
            MonitorWindow._on_destroy(w)
        self.assertTrue(w._window_destroyed)
        self.assertTrue(app._output_shutdown_in_progress)
        SpaceWeatherApplication.request_quit(app)
        SpaceWeatherApplication.do_activate(app)
        app.get_windows.assert_not_called()
        app.quit.assert_not_called()
        w.destroy = Mock()
        MonitorWindow._finish_shutdown(w, True)
        w.destroy.assert_not_called()
        app.release.assert_called_once_with()
        app.quit.assert_called_once_with()
        self.assertTrue(app._output_shutdown_passed)
        self.assertFalse(app._output_shutdown_in_progress)

    def test_shutdown_after_deadline_cannot_claim_pass(self):
        w = self.window()
        w._closing = True
        w._shutdown_deadline = 105
        w.outputs.shutdown_complete = True
        with patch("space_weather_monitor.app.monotonic", return_value=106):
            self.assertFalse(MonitorWindow._output_tick(w))
        w._finish_shutdown.assert_called_once_with(False)

    def test_output_health_rerender_does_not_recognize_or_change_check_time(self):
        w = self.window()
        w.snapshot = snapshot()
        w._render = Mock()
        w.outputs.failures = ("speech: failed",)
        MonitorWindow._sync_output_health(w)
        MonitorWindow._sync_output_health(w)
        w._render.assert_called_once_with(w.snapshot, ("speech: failed",))
        self.assertEqual(w.last_check_completed_at_utc, NOW)
        w.outputs.recognize.assert_not_called()
        w.history.append_snapshot.assert_not_called()

    def test_immediate_manual_failure_matches_identity(self):
        w = self.window()
        w._collect_manual_results = lambda: MonitorWindow._collect_manual_results(w)
        ident = TransactionId("test", 1)
        def manual(_):
            w.outputs.results = (OutputResult(ident, "notification", "saturated",
                                              "queue full", 0, 0),)
            return ident
        w.outputs.manual.side_effect = manual
        MonitorWindow._submit_manual(w, "notification")
        w._show_manual_failure.assert_called_once_with("Notification test failed", "queue full")
        self.assertEqual(w._manual_pending, {})

    def test_actual_coordinator_persists_before_history_and_admits_after(self):
        import test_operational_outputs as composition
        fixture = composition.CompositionTests(
            "test_recognition_persists_before_admission_without_ready_bus")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        w = self.window()
        w.outputs = fixture.outputs
        result = composition.snapshot(6)
        order = []
        def render(*_args):
            durable = fixture.store.load().state
            self.assertTrue(durable["channels"]["notification"]["active"])
            self.assertEqual(durable["channels"]["notification"]["episode"], 1)
            self.assertEqual(w.outputs.notification_waiting, 0)
            self.assertEqual(fixture.audio_calls, [])
            order.append("render")
        def history(*_args):
            self.assertEqual(w.outputs.notification_waiting, 0)
            order.append("history")
        w._render = Mock(side_effect=render)
        w.history.append_snapshot.side_effect = history
        with patch("space_weather_monitor.app.utc_now", return_value=NOW):
            MonitorWindow._apply_snapshot(w, result)
        self.assertEqual(order, ["render", "history"])
        self.assertEqual(w.outputs.notification_waiting, 1)
        self.assertEqual(fixture.audio_calls, [])
        fixture.wait_audio()
        self.assertEqual(fixture.audio_calls[0].event.kind, "kp_combined")
        self.assertEqual(w.last_check_completed_at_utc, NOW)

    def test_actual_coordinator_save_failure_still_renders_and_records(self):
        import test_operational_outputs as composition
        from space_weather_monitor.notification_persistence import SaveResult, SaveStatus
        fixture = composition.CompositionTests(
            "test_save_failure_no_replay_on_later_recognition")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        w = self.window()
        w.outputs = fixture.outputs
        w._render = Mock()
        result = composition.snapshot(6)
        with (patch("space_weather_monitor.app.utc_now", return_value=NOW),
              patch.object(fixture.store, "commit",
                           return_value=SaveResult(SaveStatus.FAILED, "disk failure"))):
            MonitorWindow._apply_snapshot(w, result)
        self.assertEqual(w.last_check_completed_at_utc, NOW)
        self.assertIn("disk failure", w._render.call_args.args[1][0])
        w.history.append_snapshot.assert_called_once_with(result, NOW)
        self.assertTrue(fixture.journal.dirty)
        self.assertEqual(w.outputs.notification_waiting, 0)
        self.assertEqual(fixture.audio_calls, [])

    def test_smoke_mode_blocks_manual_refresh_and_output(self):
        w = self.window()
        w._smoke_mode = True
        w._poll_in_progress = False
        with patch("space_weather_monitor.app.threading.Thread") as thread:
            MonitorWindow.refresh(w, manual=True)
        thread.assert_not_called()
        MonitorWindow._submit_manual(w, "speech")
        MonitorWindow._submit_manual(w, "notification")
        w.outputs.manual.assert_not_called()
        with patch("space_weather_monitor.app.Gio.DesktopAppInfo") as launch:
            MonitorWindow._open_history_viewer(w)
        launch.new.assert_not_called()

    def test_remote_registration_refused_without_forwarding_activation(self):
        app = SimpleNamespace(_output_factory=Mock(), register=Mock(return_value=True),
                              get_is_remote=Mock(return_value=True))
        with patch("sys.stderr"):
            self.assertEqual(SpaceWeatherApplication.run(app, []), 2)
        app.register.assert_called_once_with(None)
        app._output_factory.assert_not_called()
