from __future__ import annotations

import ast
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, call, patch

from space_weather_monitor.app import MonitorWindow
from space_weather_monitor.config import DEFAULT_CONFIG
from space_weather_monitor.models import KpObservation, SpaceWeatherSnapshot


UTC = timezone.utc
NOW = datetime(2026, 8, 3, 18, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "space_weather_monitor" / "app.py"
VIEW_PATH = ROOT / "space_weather_monitor" / "landing_page_view.py"


def snapshot(
    *,
    fetched_at: datetime = NOW - timedelta(minutes=15),
    errors: dict[str, str] | None = None,
    with_primary: bool = True,
) -> SpaceWeatherSnapshot:
    result = SpaceWeatherSnapshot(fetched_at_utc=fetched_at)
    if with_primary:
        result.kp = KpObservation(
            time_utc=NOW,
            estimated_kp=3.0,
            kp_code="3.00",
            integer_kp=3,
            source_kind="three_hour_current_estimated",
            source_label="test",
            period_hours=3,
        )
    if errors:
        result.errors.update(errors)
    return result


def application_window(*, accepted_at: datetime | None = None) -> SimpleNamespace:
    view = SimpleNamespace(
        render=Mock(),
        set_refresh_in_progress=Mock(),
        set_appearance=Mock(),
    )
    window = SimpleNamespace(
        _closing=False,
        last_check_completed_at_utc=accepted_at,
        _retained_output_failures=(),
        _poll_in_progress=True,
        _manual_refresh_in_progress=False,
        _monitoring_paused=False,
        snapshot=None,
        outputs=SimpleNamespace(recognize=Mock(return_value=object()), admit=Mock(),
                                failures=(), update_config=Mock()),
        _sync_output_health=Mock(),
        config=deepcopy(DEFAULT_CONFIG),
        appearance_state=None,
        client=object(),
        landing_page_view=view,
        _start_monitoring=False,
        _schedule_timer=Mock(),
        _poll_worker=Mock(),
        set_keep_above=Mock(),
        _update_mute_button=Mock(),
        _panel=SimpleNamespace(
            update=Mock(),
            set_paused=Mock(),
            close=Mock(),
        ),
    )
    window._render = MethodType(MonitorWindow._render, window)
    return window


class RefreshEntryPathTests(unittest.TestCase):
    def test_initial_refresh_acceptance_resets_checked_age(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window._poll_in_progress = False
        window._initial_refresh_id = 41
        window.refresh = Mock(wraps=MethodType(MonitorWindow.refresh, window))
        worker = Mock()

        with patch(
            "space_weather_monitor.app.threading.Thread",
            return_value=worker,
        ):
            continuation = MonitorWindow._initial_refresh(window)

        self.assertFalse(continuation)
        self.assertIsNone(window._initial_refresh_id)
        window.refresh.assert_called_once_with()
        worker.start.assert_called_once_with()
        self.assertEqual(previous, window.last_check_completed_at_utc)

        result = snapshot(fetched_at=NOW - timedelta(minutes=15))
        with (
            patch("space_weather_monitor.app.utc_now", return_value=NOW),
        ):
            MonitorWindow._apply_snapshot(window, result)

        page_state = window.landing_page_view.render.call_args.args[0]
        self.assertEqual(NOW, window.last_check_completed_at_utc)
        self.assertIn("checked 0s ago", page_state.data_health.text)
        self.assertNotIn("15m", page_state.data_health.text)

    def test_periodic_refresh_acceptance_resets_checked_age(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window._poll_in_progress = False
        window._timer_id = 42
        window.refresh = Mock(wraps=MethodType(MonitorWindow.refresh, window))
        worker = Mock()

        with patch(
            "space_weather_monitor.app.threading.Thread",
            return_value=worker,
        ):
            continuation = MonitorWindow._poll_timer_tick(window)

        self.assertTrue(continuation)
        window.refresh.assert_called_once_with()
        worker.start.assert_called_once_with()
        self.assertEqual(previous, window.last_check_completed_at_utc)

        with (
            patch("space_weather_monitor.app.utc_now", return_value=NOW),
        ):
            MonitorWindow._apply_snapshot(window, snapshot())

        self.assertEqual(NOW, window.last_check_completed_at_utc)

    def test_manual_refresh_resets_only_after_acceptance(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window._poll_in_progress = False
        window.refresh = Mock(wraps=MethodType(MonitorWindow.refresh, window))
        worker = Mock()

        with patch(
            "space_weather_monitor.app.threading.Thread",
            return_value=worker,
        ):
            MonitorWindow._manual_refresh(window)

        window.refresh.assert_called_once_with(manual=True)
        worker.start.assert_called_once_with()
        self.assertEqual(previous, window.last_check_completed_at_utc)
        self.assertTrue(window._manual_refresh_in_progress)
        window.landing_page_view.set_refresh_in_progress.assert_called_once_with(True)

        with (
            patch("space_weather_monitor.app.utc_now", return_value=NOW),
        ):
            MonitorWindow._apply_snapshot(window, snapshot())

        self.assertEqual(NOW, window.last_check_completed_at_utc)
        self.assertFalse(window._manual_refresh_in_progress)
        self.assertEqual(
            [call(True), call(False)],
            window.landing_page_view.set_refresh_in_progress.call_args_list,
        )

    def test_manual_refresh_while_paused_accepts_without_resuming(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window._monitoring_paused = True
        window._poll_in_progress = False
        window.refresh = Mock(wraps=MethodType(MonitorWindow.refresh, window))
        worker = Mock()

        with patch(
            "space_weather_monitor.app.threading.Thread",
            return_value=worker,
        ):
            MonitorWindow._manual_refresh(window)

        worker.start.assert_called_once_with()
        self.assertTrue(window._monitoring_paused)
        window._schedule_timer.assert_not_called()
        self.assertEqual(previous, window.last_check_completed_at_utc)

        with (
            patch("space_weather_monitor.app.utc_now", return_value=NOW),
        ):
            MonitorWindow._apply_snapshot(window, snapshot())

        self.assertEqual(NOW, window.last_check_completed_at_utc)
        self.assertTrue(window._monitoring_paused)
        window._schedule_timer.assert_not_called()


class AcceptedCompletionTests(unittest.TestCase):
    def test_in_flight_result_remains_acceptable_after_pause(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window._monitoring_paused = True
        window._poll_in_progress = True

        with (
            patch("space_weather_monitor.app.utc_now", return_value=NOW),
        ):
            MonitorWindow._apply_snapshot(window, snapshot())

        self.assertEqual(NOW, window.last_check_completed_at_utc)
        self.assertFalse(window._poll_in_progress)
        self.assertTrue(window._monitoring_paused)
        window.outputs.recognize.assert_called_once_with(window.snapshot)

    def test_delayed_fetch_displays_zero_age_when_accepted(self) -> None:
        window = application_window()
        result = snapshot(fetched_at=NOW - timedelta(minutes=15))

        with (
            patch(
                "space_weather_monitor.app.utc_now",
                side_effect=(NOW, NOW + timedelta(milliseconds=900)),
            ),
        ):
            MonitorWindow._apply_snapshot(window, result)

        page_state = window.landing_page_view.render.call_args.args[0]
        self.assertEqual(NOW, window.last_check_completed_at_utc)
        self.assertIn("checked 0s ago", page_state.data_health.text)
        self.assertNotIn("15m", page_state.data_health.text)

    def test_partial_and_offline_accepted_results_reset_checked_age(self) -> None:
        for result in (
            snapshot(errors={"outlook": "optional source failed"}),
            snapshot(errors={"kp": "no authority"}, with_primary=False),
        ):
            with self.subTest(errors=result.errors):
                previous = NOW - timedelta(minutes=5)
                window = application_window(accepted_at=previous)
                with (
                    patch("space_weather_monitor.app.utc_now", return_value=NOW),
                ):
                    MonitorWindow._apply_snapshot(window, result)
                self.assertEqual(NOW, window.last_check_completed_at_utc)

    def test_result_rejected_by_shutdown_guard_does_not_reset_age(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window._closing = True

        with patch("space_weather_monitor.app.utc_now") as clock:
            continuation = MonitorWindow._apply_snapshot(window, snapshot())

        self.assertFalse(continuation)
        self.assertEqual(previous, window.last_check_completed_at_utc)
        clock.assert_not_called()
        window.outputs.recognize.assert_not_called()

    def test_completion_is_recorded_before_recognition_persist_render_and_admit(self) -> None:
        window = application_window(accepted_at=NOW - timedelta(minutes=5))
        plan = object()
        order = []

        def recognize(_snapshot):
            self.assertEqual(NOW, window.last_check_completed_at_utc)
            order.append("recognize/persist")
            return plan

        window.outputs.recognize.side_effect = recognize
        window.outputs.failures = ("speech failed",)
        window._render = Mock(side_effect=lambda *_: order.append("render"))
        window.outputs.admit.side_effect = lambda _: order.append("admit")

        with patch("space_weather_monitor.app.utc_now", return_value=NOW):
            MonitorWindow._apply_snapshot(window, snapshot())

        self.assertEqual(("speech failed",), window._retained_output_failures)
        self.assertEqual(["recognize/persist", "render", "admit"], order)
        window.outputs.admit.assert_called_once_with(plan)
        window._render.assert_called_once_with(window.snapshot, ("speech failed",))

    def test_refresh_start_has_no_completion_timestamp_assignment(self) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        monitor = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "MonitorWindow"
        )
        assigning_methods = []
        for method in monitor.body:
            if not isinstance(method, ast.FunctionDef):
                continue
            segment = ast.get_source_segment(source, method) or ""
            if "self.last_check_completed_at_utc = utc_now()" in segment:
                assigning_methods.append(method.name)
        self.assertEqual(["_apply_snapshot"], assigning_methods)


class StatusTimerTests(unittest.TestCase):
    def test_status_ticks_advance_age_and_reuse_retained_failures(self) -> None:
        window = application_window(accepted_at=NOW)
        window.snapshot = snapshot(fetched_at=NOW - timedelta(hours=1))
        window._retained_output_failures = ("notification failed",)

        with patch(
            "space_weather_monitor.app.utc_now",
            side_effect=(NOW + timedelta(seconds=1), NOW + timedelta(seconds=61)),
        ):
            self.assertTrue(MonitorWindow._status_timer_tick(window))
            first = window.landing_page_view.render.call_args.args[0]
            self.assertTrue(MonitorWindow._status_timer_tick(window))
            second = window.landing_page_view.render.call_args.args[0]

        self.assertIn("checked 1s ago", first.data_health.text)
        self.assertIn("checked 1m ago", second.data_health.text)
        self.assertEqual(
            ("notification failed",),
            second.data_health.output_failures,
        )
        window._update_mute_button.assert_not_called()

    def test_status_tick_before_first_accepted_snapshot_is_no_op(self) -> None:
        window = application_window()
        render = Mock()
        window._render = render

        self.assertTrue(MonitorWindow._status_timer_tick(window))

        render.assert_not_called()

    def test_status_tick_stops_and_clears_identifier_during_shutdown(self) -> None:
        window = application_window(accepted_at=NOW)
        window._closing = True
        window._status_timer_id = 17

        self.assertFalse(MonitorWindow._status_timer_tick(window))
        self.assertIsNone(window._status_timer_id)

    def test_repeated_scheduling_creates_no_duplicate_status_timer(self) -> None:
        window = SimpleNamespace(_closing=False, _status_timer_id=None)
        window._status_timer_tick = Mock()

        with patch(
            "space_weather_monitor.app.GLib.timeout_add_seconds",
            return_value=71,
        ) as schedule:
            MonitorWindow._schedule_status_timer(window)
            MonitorWindow._schedule_status_timer(window)

        schedule.assert_called_once_with(1, window._status_timer_tick)
        self.assertEqual(71, window._status_timer_id)

    def test_shutdown_removes_status_timer_with_refresh_sources(self) -> None:
        window = SimpleNamespace(
            _closing=False,
            _remove_source=Mock(),
            _manual_refresh_in_progress=True,
            _manual_pending={},
            _manual_error_dialog=None,
            _application_owner=SimpleNamespace(hold=Mock()),
            outputs=SimpleNamespace(begin_shutdown=Mock()),
            _schedule_output_timer=Mock(),
            _panel=SimpleNamespace(close=Mock()),
        )
        MonitorWindow._prepare_shutdown(window)

        self.assertTrue(window._closing)
        self.assertEqual(
            [
                call("_initial_refresh_id"),
                call("_timer_id"),
                call("_status_timer_id"),
            ],
            window._remove_source.call_args_list,
        )
        window.outputs.begin_shutdown.assert_called_once_with(deadline=window._shutdown_deadline)
        window._schedule_output_timer.assert_called_once_with()

    def test_status_callback_has_only_presentation_call_authority(self) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        callback = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_status_timer_tick"
        )
        calls = {
            node.func.attr
            for node in ast.walk(callback)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
        }
        self.assertEqual({"_render"}, calls)
        segment = ast.get_source_segment(source, callback) or ""
        for forbidden in (
            "refresh",
            "fetch_snapshot",
            "engine.update",
            "notifier.deliver",
            "save_state",
            "save_config",
            "Gtk.",
            "Thread",
        ):
            self.assertNotIn(forbidden, segment)


class SettingsAndOwnershipTests(unittest.TestCase):
    def test_settings_apply_preserves_checked_age_and_output_failures(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window.snapshot = snapshot()
        window._retained_output_failures = ("speech failed",)
        window._render = Mock()
        updated = deepcopy(DEFAULT_CONFIG)
        updated["always_on_top"] = not updated["always_on_top"]

        with (
            patch("space_weather_monitor.app.save_config") as save_config,
            patch("space_weather_monitor.app.load_config", return_value=updated),
            patch("space_weather_monitor.app.NoaaClient", return_value=object()),
        ):
            MonitorWindow._apply_settings(window, updated)

        self.assertEqual(previous, window.last_check_completed_at_utc)
        self.assertEqual(("speech failed",), window._retained_output_failures)
        window._render.assert_called_once_with(
            window.snapshot,
            ("speech failed",),
        )
        window._update_mute_button.assert_called_once_with()
        save_config.assert_called_once_with(updated)

    def test_autostart_sync_failure_prevents_false_settings_success(self) -> None:
        previous = NOW - timedelta(minutes=5)
        window = application_window(accepted_at=previous)
        window.snapshot = snapshot()
        window._retained_output_failures = ("speech failed",)
        updated = deepcopy(DEFAULT_CONFIG)
        updated["autostart_enabled"] = True

        with (
            patch(
                "space_weather_monitor.app.synchronize_autostart",
                side_effect=OSError("foreign conflict"),
            ),
            patch("space_weather_monitor.app.save_config") as save_config,
            self.assertRaisesRegex(OSError, "foreign conflict"),
        ):
            MonitorWindow._apply_settings(window, updated)

        save_config.assert_not_called()
        self.assertEqual(previous, window.last_check_completed_at_utc)
        self.assertEqual(("speech failed",), window._retained_output_failures)

    def test_config_save_failure_rolls_back_autostart_transition(self) -> None:
        window = application_window(accepted_at=NOW - timedelta(minutes=5))
        updated = deepcopy(DEFAULT_CONFIG)
        updated["autostart_enabled"] = True

        with (
            patch("space_weather_monitor.app.synchronize_autostart") as sync,
            patch(
                "space_weather_monitor.app.save_config",
                side_effect=OSError("config write failed"),
            ),
            self.assertRaisesRegex(OSError, "config write failed"),
        ):
            MonitorWindow._apply_settings(window, updated)

        self.assertEqual([call(True), call(False)], sync.call_args_list)

    def test_timer_and_lifecycle_stay_in_monitor_window(self) -> None:
        app_source = APP_PATH.read_text(encoding="utf-8")
        view_source = VIEW_PATH.read_text(encoding="utf-8")
        for method in (
            "_schedule_status_timer",
            "_status_timer_tick",
            "_prepare_shutdown",
        ):
            self.assertIn(f"def {method}", app_source)
            self.assertNotIn(f"def {method}", view_source)
        for forbidden in (
            "timeout_add",
            "timeout_add_seconds",
            "idle_add",
            "Thread",
        ):
            self.assertNotIn(forbidden, view_source)

    def test_header_and_footer_consume_same_resolved_health_text(self) -> None:
        source = VIEW_PATH.read_text(encoding="utf-8")
        self.assertIn("self.header_context.set_text(health.text)", source)
        self.assertIn("self.health_footer.set_text(health.text)", source)


if __name__ == "__main__":
    unittest.main()
