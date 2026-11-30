from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from space_weather_monitor.app import Gdk, MonitorWindow, SpaceWeatherApplication


ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "space_weather_monitor" / "app.py"
MAIN_PATH = ROOT / "space_weather_monitor" / "main.py"


class LifecycleContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = APP_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.main_source = MAIN_PATH.read_text(encoding="utf-8")

    def test_initial_idle_refresh_is_one_shot_wrapper(self) -> None:
        self.assertIn("GLib.idle_add(self._initial_refresh)", self.source)
        self.assertNotIn("GLib.idle_add(self.refresh)", self.source)
        method = next(
            node for node in ast.walk(self.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_initial_refresh"
        )
        returns = [node for node in ast.walk(method) if isinstance(node, ast.Return)]
        self.assertTrue(any(isinstance(node.value, ast.Constant) and node.value.value is False for node in returns))

    def test_periodic_timer_uses_dedicated_callback(self) -> None:
        self.assertIn("self._poll_timer_tick", self.source)
        self.assertIn('self._remove_source("_timer_id")', self.source)

    def test_status_timer_uses_separate_one_second_callback(self) -> None:
        self.assertIn("def _schedule_status_timer", self.source)
        self.assertIn("self._status_timer_tick", self.source)
        self.assertIn("self._status_timer_id", self.source)
        self.assertIn("GLib.timeout_add_seconds(\n            1,", self.source)

    def test_window_close_and_explicit_quit_have_distinct_paths(self) -> None:
        self.assertIn('self.connect("delete-event", self._on_delete_event)', self.source)
        self.assertIn('self.connect("destroy", self._on_destroy)', self.source)
        self.assertIn("self.hide_to_panel()", self.source)
        self.assertIn("def request_shutdown", self.source)
        self.assertIn("application.quit()", self.source)

    def test_shutdown_removes_refresh_sources(self) -> None:
        prepare_start = self.source.index("    def _prepare_shutdown")
        request_start = self.source.index("    def request_shutdown", prepare_start)
        block = self.source[prepare_start:request_start]
        self.assertIn('self._remove_source("_initial_refresh_id")', block)
        self.assertIn('self._remove_source("_timer_id")', block)
        self.assertIn('self._remove_source("_status_timer_id")', block)

    def test_ctrl_q_and_unix_signals_share_quit_path(self) -> None:
        self.assertIn('self.set_accels_for_action("app.quit", ["<Primary>q"])', self.source)
        self.assertIn("signal.SIGINT", self.source)
        self.assertIn("signal.SIGTERM", self.source)
        self.assertIn("self.request_quit()", self.source)

    def test_host_shutdown_smoke_test_is_available(self) -> None:
        self.assertIn('"--shutdown-smoke-test"', self.main_source)
        self.assertIn("SHUTDOWN_SMOKE_TEST=PASS", self.source)


class PanelResidencyLifecycleTests(unittest.TestCase):
    def test_close_hides_without_mutating_runtime_authorities(self) -> None:
        timestamp = object()
        snapshot = object()
        window = SimpleNamespace(
            _closing=False,
            _panel=SimpleNamespace(is_usable=Mock(return_value=True)),
            hide=Mock(),
            request_shutdown=Mock(),
            _timer_id=12,
            _status_timer_id=13,
            last_check_completed_at_utc=timestamp,
            snapshot=snapshot,
        )
        window.hide_to_panel = lambda: MonitorWindow.hide_to_panel(window)

        self.assertTrue(MonitorWindow._on_delete_event(window))

        window.hide.assert_called_once_with()
        window.request_shutdown.assert_not_called()
        self.assertFalse(window._closing)
        self.assertEqual(12, window._timer_id)
        self.assertEqual(13, window._status_timer_id)
        self.assertIs(timestamp, window.last_check_completed_at_utc)
        self.assertIs(snapshot, window.snapshot)

    def test_unusable_panel_close_uses_reachable_terminal_fallback(self) -> None:
        window = SimpleNamespace(
            _closing=False,
            _panel=SimpleNamespace(is_usable=Mock(return_value=False)),
            hide=Mock(),
            request_shutdown=Mock(),
        )
        window.hide_to_panel = lambda: MonitorWindow.hide_to_panel(window)

        self.assertTrue(MonitorWindow._on_delete_event(window))

        window.hide.assert_not_called()
        window.request_shutdown.assert_called_once_with()

    def test_restore_operates_on_existing_window(self) -> None:
        window = SimpleNamespace(
            _closing=False,
            show_all=Mock(),
            deiconify=Mock(),
            present=Mock(),
        )

        MonitorWindow.present_existing(window)

        window.show_all.assert_called_once_with()
        window.deiconify.assert_called_once_with()
        window.present.assert_called_once_with()

    def test_minimize_hides_to_usable_panel_without_shutdown(self) -> None:
        timestamp = object()
        window = SimpleNamespace(
            _panel=SimpleNamespace(is_usable=Mock(return_value=True)),
            hide=Mock(),
            _closing=False,
            _timer_id=12,
            _status_timer_id=13,
            last_check_completed_at_utc=timestamp,
        )
        event = SimpleNamespace(
            changed_mask=Gdk.WindowState.ICONIFIED,
            new_window_state=Gdk.WindowState.ICONIFIED,
        )

        handled = MonitorWindow._on_window_state_event(window, None, event)

        self.assertTrue(handled)
        window.hide.assert_called_once_with()
        self.assertFalse(window._closing)
        self.assertEqual(12, window._timer_id)
        self.assertEqual(13, window._status_timer_id)
        self.assertIs(timestamp, window.last_check_completed_at_utc)

    def test_pause_stops_only_automatic_acquisition_sources(self) -> None:
        timestamp = object()
        snapshot = object()
        window = SimpleNamespace(
            _closing=False,
            _monitoring_paused=False,
            _remove_source=Mock(),
            _panel=SimpleNamespace(set_paused=Mock()),
            _status_timer_id=21,
            last_check_completed_at_utc=timestamp,
            snapshot=snapshot,
        )

        MonitorWindow.pause_monitoring(window)

        self.assertTrue(window._monitoring_paused)
        self.assertEqual(
            [call("_initial_refresh_id"), call("_timer_id")],
            window._remove_source.call_args_list,
        )
        self.assertEqual(21, window._status_timer_id)
        self.assertIs(timestamp, window.last_check_completed_at_utc)
        self.assertIs(snapshot, window.snapshot)
        window._panel.set_paused.assert_called_once_with(True)

    def test_resume_restores_one_timer_and_one_immediate_refresh(self) -> None:
        timestamp = object()
        window = SimpleNamespace(
            _closing=False,
            _monitoring_paused=True,
            _start_monitoring=True,
            _poll_in_progress=False,
            _schedule_timer=Mock(),
            _panel=SimpleNamespace(set_paused=Mock()),
            refresh=Mock(),
            last_check_completed_at_utc=timestamp,
        )

        MonitorWindow.resume_monitoring(window)
        MonitorWindow.resume_monitoring(window)

        self.assertFalse(window._monitoring_paused)
        window._schedule_timer.assert_called_once_with()
        window.refresh.assert_called_once_with()
        self.assertIs(timestamp, window.last_check_completed_at_utc)

    def test_resume_does_not_duplicate_in_flight_acquisition(self) -> None:
        window = SimpleNamespace(
            _closing=False,
            _monitoring_paused=True,
            _start_monitoring=True,
            _poll_in_progress=True,
            _schedule_timer=Mock(),
            _panel=SimpleNamespace(set_paused=Mock()),
            refresh=Mock(),
        )

        MonitorWindow.resume_monitoring(window)

        window._schedule_timer.assert_called_once_with()
        window.refresh.assert_not_called()

    def test_repeated_periodic_scheduling_replaces_instead_of_duplicates(self) -> None:
        window = SimpleNamespace(
            _closing=False,
            _monitoring_paused=False,
            _timer_id=None,
            config={"poll_interval_seconds": 60},
            _remove_source=Mock(),
            _poll_timer_tick=Mock(),
        )
        with patch(
            "space_weather_monitor.app.GLib.timeout_add_seconds",
            side_effect=(31, 32),
        ) as add_timer:
            MonitorWindow._schedule_timer(window)
            MonitorWindow._schedule_timer(window)

        self.assertEqual(2, add_timer.call_count)
        self.assertEqual(
            [call("_timer_id"), call("_timer_id")],
            window._remove_source.call_args_list,
        )
        self.assertEqual(32, window._timer_id)

    def _startup_visibility_fixture(self, *, usable=False, visible=False, closing=False):
        application = SimpleNamespace(_initial_visibility_source_id=77)
        window = SimpleNamespace(
            _closing=closing,
            get_visible=Mock(return_value=visible),
            _panel=SimpleNamespace(is_usable=Mock(return_value=usable)),
            present_existing=Mock(),
        )
        return application, window

    def test_start_hidden_retries_until_panel_becomes_usable(self) -> None:
        application, window = self._startup_visibility_fixture()
        deadline = 115.0
        with patch("space_weather_monitor.app.monotonic", return_value=100.25):
            self.assertTrue(SpaceWeatherApplication._finish_initial_visibility(
                application, window, deadline))
        self.assertEqual(77, application._initial_visibility_source_id)
        window.present_existing.assert_not_called()
        with patch("space_weather_monitor.app.monotonic", return_value=114.75):
            self.assertTrue(SpaceWeatherApplication._finish_initial_visibility(
                application, window, deadline))
        window._panel.is_usable.return_value = True
        self.assertFalse(SpaceWeatherApplication._finish_initial_visibility(
            application, window, deadline))
        self.assertIsNone(application._initial_visibility_source_id)
        window.present_existing.assert_not_called()

    def test_start_hidden_falls_back_at_deadline_when_panel_is_unusable(self) -> None:
        application, window = self._startup_visibility_fixture()
        with patch("space_weather_monitor.app.monotonic", return_value=115.0):
            self.assertFalse(SpaceWeatherApplication._finish_initial_visibility(
                application, window, 115.0))
        self.assertIsNone(application._initial_visibility_source_id)
        window.present_existing.assert_called_once_with()

    def test_start_hidden_remains_hidden_with_immediately_usable_panel(self) -> None:
        application, window = self._startup_visibility_fixture(usable=True)
        self.assertFalse(SpaceWeatherApplication._finish_initial_visibility(
            application, window, 115.0))
        self.assertIsNone(application._initial_visibility_source_id)
        window.present_existing.assert_not_called()

    def test_start_hidden_accepts_usable_panel_at_deadline(self) -> None:
        application, window = self._startup_visibility_fixture(usable=True)
        with patch("space_weather_monitor.app.monotonic", return_value=115.0):
            self.assertFalse(SpaceWeatherApplication._finish_initial_visibility(
                application, window, 115.0))
        self.assertIsNone(application._initial_visibility_source_id)
        window.present_existing.assert_not_called()

    def test_startup_visibility_retry_respects_manual_open_and_shutdown(self) -> None:
        for state in ({"visible": True}, {"closing": True}):
            with self.subTest(state=state):
                application, window = self._startup_visibility_fixture(**state)
                self.assertFalse(SpaceWeatherApplication._finish_initial_visibility(
                    application, window, 115.0))
                self.assertIsNone(application._initial_visibility_source_id)
                window._panel.is_usable.assert_not_called()
                window.present_existing.assert_not_called()

    def test_startup_visibility_uses_bounded_timer(self) -> None:
        application = SimpleNamespace(
            _output_shutdown_in_progress=False,
            _output_factory=Mock(),
            _shutdown_smoke_test=False,
            _settings_smoke_test=False,
            get_windows=Mock(return_value=[]),
            _finish_initial_visibility=Mock(),
            _initial_visibility_source_id=None,
        )
        with patch("space_weather_monitor.app.MonitorWindow") as window_factory, \
                patch("space_weather_monitor.app.monotonic", return_value=100.0), \
                patch("space_weather_monitor.app.GLib.timeout_add", return_value=77) as timer:
            window = window_factory.return_value
            window.config = {"start_hidden_in_panel": True}
            SpaceWeatherApplication.do_activate(application)
            timer.assert_called_once_with(250, application._finish_initial_visibility, window, 115.0)
            self.assertEqual(77, application._initial_visibility_source_id)
            window.present_existing.assert_not_called()

    def test_startup_visible_preference_does_not_wait_for_panel(self) -> None:
        application = SimpleNamespace(
            _output_shutdown_in_progress=False,
            _output_factory=Mock(),
            _shutdown_smoke_test=False,
            _settings_smoke_test=False,
            get_windows=Mock(return_value=[]),
            _initial_visibility_source_id=None,
        )
        with patch("space_weather_monitor.app.MonitorWindow") as window_factory, \
                patch("space_weather_monitor.app.GLib.timeout_add") as timer:
            window = window_factory.return_value
            window.config = {"start_hidden_in_panel": False}
            SpaceWeatherApplication.do_activate(application)
            timer.assert_not_called()
            window.present_existing.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
