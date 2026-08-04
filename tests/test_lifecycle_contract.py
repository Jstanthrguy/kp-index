from __future__ import annotations

import ast
import unittest
from pathlib import Path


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

    def test_window_close_has_explicit_shutdown_path(self) -> None:
        self.assertIn('self.connect("delete-event", self._on_delete_event)', self.source)
        self.assertIn('self.connect("destroy", self._on_destroy)', self.source)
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


if __name__ == "__main__":
    unittest.main()
