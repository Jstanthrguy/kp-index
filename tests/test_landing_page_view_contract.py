from __future__ import annotations

import ast
import hashlib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "space_weather_monitor" / "app.py"
VIEW_PATH = ROOT / "space_weather_monitor" / "landing_page_view.py"
LANE_A_PATH = ROOT / "space_weather_monitor" / "landing_page.py"
LANE_A_TEST_PATH = ROOT / "tests" / "test_landing_page.py"


def class_node(tree: ast.Module, name: str) -> ast.ClassDef:
    return next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == name
    )


def method_node(owner: ast.ClassDef, name: str) -> ast.FunctionDef:
    return next(
        node
        for node in owner.body
        if isinstance(node, ast.FunctionDef) and node.name == name
    )


def imported_modules(tree: ast.AST) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


class LandingPageViewContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app_source = APP_PATH.read_text(encoding="utf-8")
        cls.view_source = VIEW_PATH.read_text(encoding="utf-8")
        cls.app_tree = ast.parse(cls.app_source)
        cls.view_tree = ast.parse(cls.view_source)
        cls.monitor = class_node(cls.app_tree, "MonitorWindow")
        cls.view = class_node(cls.view_tree, "LandingPageView")
        cls.render = method_node(cls.view, "render")
        cls.app_render = method_node(cls.monitor, "_render")

    def test_app_imports_lane_a_builder_and_view(self) -> None:
        self.assertIn("from .landing_page import build_landing_page_state", self.app_source)
        self.assertIn("from .landing_page_view import LandingPageView", self.app_source)

    def test_app_calls_builder_with_explicit_checked_time_render_time_timezone_and_failures(self) -> None:
        calls = [
            node
            for node in ast.walk(self.app_render)
            if isinstance(node, ast.Call) and call_name(node) == "build_landing_page_state"
        ]
        self.assertEqual(1, len(calls))
        keywords = {keyword.arg: keyword.value for keyword in calls[0].keywords}
        self.assertEqual(
            {
                "last_check_completed_at_utc",
                "now",
                "local_tz",
                "output_failures",
            },
            set(keywords),
        )
        self.assertIsInstance(
            keywords["last_check_completed_at_utc"],
            ast.Attribute,
        )
        self.assertEqual(
            "last_check_completed_at_utc",
            keywords["last_check_completed_at_utc"].attr,
        )
        self.assertIsInstance(keywords["now"], ast.Name)
        self.assertEqual("render_now", keywords["now"].id)
        self.assertIsInstance(keywords["local_tz"], ast.Name)
        self.assertEqual("local_tz", keywords["local_tz"].id)
        self.assertIsInstance(keywords["output_failures"], ast.Name)
        self.assertEqual("failures", keywords["output_failures"].id)
        self.assertIn("local_tz = render_now.astimezone().tzinfo", self.app_source)

    def test_app_delegates_resolved_state_to_view(self) -> None:
        self.assertIn("self.landing_page_view.render(page_state)", self.app_source)
        direct_mutations = [
            node
            for node in ast.walk(self.app_render)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"set_text", "set_markup", "set_tooltip_text"}
        ]
        self.assertEqual([], direct_mutations)

    def test_view_consumes_landing_page_state_not_snapshot(self) -> None:
        annotation = ast.unparse(self.render.args.args[1].annotation)
        self.assertEqual("LandingPageState", annotation)
        self.assertNotIn("SpaceWeatherSnapshot", self.view_source)

    def test_view_imports_no_source_alert_or_output_authority_modules(self) -> None:
        imports = imported_modules(self.view_tree)
        forbidden = {
            "noaa_client",
            "space_weather_monitor.noaa_client",
            "alert_engine",
            "space_weather_monitor.alert_engine",
            "notifiers",
            "space_weather_monitor.notifiers",
        }
        self.assertTrue(forbidden.isdisjoint(imports), imports)
        called_identifiers = {
            call_name(node)
            for node in ast.walk(self.view_tree)
            if isinstance(node, ast.Call)
        }
        for helper in (
            "active_warning_max",
            "forecast_max",
            "observed_max",
            "authoritative_hold",
            "select_operational_kp",
            "kp_class",
            "kp_to_g_level",
            "classify_data_health",
        ):
            self.assertNotIn(helper, called_identifiers)

    def test_view_creates_no_threads_or_timers(self) -> None:
        imports = imported_modules(self.view_tree)
        self.assertNotIn("threading", imports)
        for forbidden in ("Thread", "timeout_add", "timeout_add_seconds", "idle_add"):
            self.assertNotIn(forbidden, self.view_source)

    def test_view_performs_no_file_writes_or_persistence(self) -> None:
        imports = imported_modules(self.view_tree)
        self.assertTrue({"config", "pathlib", "json", "os"}.isdisjoint(imports))
        calls = {
            call_name(node)
            for node in ast.walk(self.view_tree)
            if isinstance(node, ast.Call)
        }
        forbidden = {
            "open",
            "write",
            "write_text",
            "write_bytes",
            "save_config",
            "save_state",
        }
        self.assertTrue(forbidden.isdisjoint(calls), calls & forbidden)

    def test_view_constructs_scrollable_main_content(self) -> None:
        self.assertIn("self.scrollable_content = Gtk.ScrolledWindow()", self.view_source)
        self.assertIn("Gtk.PolicyType.AUTOMATIC", self.view_source)
        self.assertIn("self.scrollable_content.set_vexpand(True)", self.view_source)
        self.assertLess(
            self.view_source.index("self.root.pack_start(self.scrollable_content"),
            self.view_source.index("self.root.pack_end(self.controls"),
        )

    def test_main_window_is_resizable_with_bounded_geometry(self) -> None:
        self.assertIn("self.set_default_size(640, 700)", self.app_source)
        self.assertIn("self.set_size_request(480, 520)", self.app_source)
        self.assertIn("self.set_resizable(True)", self.app_source)
        self.assertNotIn("self.set_resizable(False)", self.app_source)

    def test_all_operational_controls_are_constructed_and_connected(self) -> None:
        for label in ("Refresh", "Details", "Settings", "Mute 1 hour", "Test"):
            self.assertIn(f'label="{label}"', self.view_source)
        for callback in (
            "self._manual_refresh",
            "self._open_details",
            "self._open_settings",
            "self._toggle_mute",
            "self._test_notification",
            "self._test_speech",
        ):
            self.assertIn(callback, self.app_source)

    def test_hero_uses_only_resolved_hero_state_for_semantics_and_gradient(self) -> None:
        render_source = ast.get_source_segment(self.view_source, self.render) or ""
        self.assertIn("hero = state.hero", render_source)
        for field in (
            "hero.authority_label",
            "hero.value_text",
            "hero.g_label",
            "hero.interval_text",
            "hero.primary_color",
        ):
            self.assertIn(field, render_source)
        treatment = method_node(self.view, "_update_hero_treatment")
        treatment_source = ast.get_source_segment(self.view_source, treatment) or ""
        self.assertNotIn("hold", treatment_source.lower())
        self.assertIn("primary_color", treatment_source)

    def test_operational_hold_has_a_separate_widget_and_semantic_classes(self) -> None:
        self.assertIn("self.hold_badge", self.view_source)
        self.assertIn("hold = state.operational_hold", self.view_source)
        self.assertIn("OPERATIONAL ALERT HELD", self.view_source)
        for hold_class in ("hold-g1", "hold-g2", "hold-g3", "hold-g4", "hold-g5"):
            self.assertIn(hold_class, self.view_source)

    def test_all_four_decision_summaries_are_explicit(self) -> None:
        for state_name in (
            "state.developing_minute",
            "state.completed_observation",
            "state.active_warning",
            "state.forecast_maximum",
        ):
            self.assertIn(state_name, self.view_source)
        for heading in (
            "DEVELOPING 1-MINUTE ESTIMATE",
            "LATEST COMPLETED OBSERVATION",
            "STRONGEST ACTIVE WARNING",
            "NEXT 24-HOUR FORECAST MAXIMUM",
        ):
            self.assertIn(heading, self.view_source)

    def test_official_context_uses_watch_first_and_marks_it_future(self) -> None:
        render_source = ast.get_source_segment(self.view_source, self.render) or ""
        self.assertLess(render_source.index("if watch.available"), render_source.index("elif official.available"))
        self.assertIn("FUTURE CONTEXT · NOAA WATCH", render_source)
        self.assertIn("OFFICIAL CONTEXT UNAVAILABLE", render_source)

    def test_health_footer_uses_resolved_health_text_and_tooltip(self) -> None:
        self.assertIn("self.health_footer", self.view_source)
        self.assertIn("health = state.data_health", self.view_source)
        self.assertIn("self.health_footer.set_text(health.text)", self.view_source)
        self.assertIn("self.health_footer.set_tooltip_text(health.tooltip)", self.view_source)
        for code in ("current", "partial", "degraded", "stale", "offline"):
            self.assertIn(f"health-{code}", self.view_source)

    def test_widgets_and_signal_handlers_are_not_created_during_render(self) -> None:
        render_source = ast.get_source_segment(self.view_source, self.render) or ""
        self.assertNotIn("Gtk.", render_source)
        self.assertNotIn(".connect(", render_source)
        self.assertNotIn("pack_start", render_source)
        self.assertNotIn("attach(", render_source)

    def test_css_providers_are_created_and_registered_once_then_reused(self) -> None:
        initializer = method_node(self.view, "__init__")
        initializer_source = ast.get_source_segment(self.view_source, initializer) or ""
        render_source = ast.get_source_segment(self.view_source, self.render) or ""
        self.assertEqual(2, initializer_source.count("Gtk.CssProvider()"))
        self.assertEqual(2, initializer_source.count("add_provider_for_screen"))
        self.assertNotIn("CssProvider", render_source)
        self.assertNotIn("add_provider_for_screen", render_source)
        self.assertIn("self._hero_provider.load_from_data", self.view_source)
        self.assertIn("if css_key == self._hero_css_key", self.view_source)

    def test_view_does_not_reformat_resolved_times(self) -> None:
        self.assertNotIn("strftime", self.view_source)
        self.assertNotIn("astimezone", self.view_source)
        self.assertNotIn("utc_now", self.view_source)

    def test_no_appearance_configuration_keys_are_introduced(self) -> None:
        combined = self.app_source + self.view_source
        for key in (
            "appearance_mode",
            "palette",
            "gradient_strength",
            "custom_color",
            "reduced_effects",
            "dark_mode",
            "light_mode",
        ):
            self.assertNotIn(key, combined)

    def test_lifecycle_methods_remain_owned_by_monitor_window(self) -> None:
        monitor_methods = {
            node.name for node in self.monitor.body if isinstance(node, ast.FunctionDef)
        }
        view_methods = {
            node.name for node in self.view.body if isinstance(node, ast.FunctionDef)
        }
        required = {
            "_schedule_timer",
            "_schedule_status_timer",
            "_initial_refresh",
            "_poll_timer_tick",
            "_status_timer_tick",
            "refresh",
            "_poll_worker",
            "_apply_snapshot",
            "_prepare_shutdown",
            "request_shutdown",
        }
        self.assertTrue(required.issubset(monitor_methods))
        self.assertTrue(required.isdisjoint(view_methods))

    def test_status_timer_is_monitor_owned_duplicate_safe_and_one_second(self) -> None:
        schedule = method_node(self.monitor, "_schedule_status_timer")
        source = ast.get_source_segment(self.app_source, schedule) or ""
        self.assertIn("self._status_timer_id is not None", source)
        self.assertIn("GLib.timeout_add_seconds", source)
        self.assertIn("1,", source)
        self.assertIn("self._status_timer_tick", source)

    def test_status_tick_uses_only_accepted_presentation_authorities(self) -> None:
        callback = method_node(self.monitor, "_status_timer_tick")
        source = ast.get_source_segment(self.app_source, callback) or ""
        self.assertIn("self.snapshot is not None", source)
        self.assertIn("self.last_check_completed_at_utc is not None", source)
        self.assertIn(
            "self._render(self.snapshot, self._retained_output_failures)",
            source,
        )
        for forbidden in (
            "refresh(",
            "fetch_snapshot",
            "engine.update",
            "notifier.deliver",
            "save_state",
            "save_config",
            "Gtk.",
            "Thread",
        ):
            self.assertNotIn(forbidden, source)

    def test_snapshot_recognition_persist_render_history_admit_order(self) -> None:
        apply_snapshot = method_node(self.monitor, "_apply_snapshot")
        source = ast.get_source_segment(self.app_source, apply_snapshot) or ""
        ordered = (
            "self.last_check_completed_at_utc = utc_now()",
            "self.snapshot = snapshot",
            "plan = self.outputs.recognize(snapshot)",
            "self._render(snapshot, self._retained_output_failures)",
            "history.append_snapshot(snapshot, self.last_check_completed_at_utc)",
            "self.outputs.admit(plan)",
        )
        positions = [source.index(fragment) for fragment in ordered]
        self.assertEqual(sorted(positions), positions)

    def test_settings_rerender_preserves_checked_time_and_output_failures(self) -> None:
        apply_settings = method_node(self.monitor, "_apply_settings")
        source = ast.get_source_segment(self.app_source, apply_settings) or ""
        self.assertIn(
            "self._render(self.snapshot, self._retained_output_failures)",
            source,
        )
        self.assertNotIn("last_check_completed_at_utc =", source)
        self.assertNotIn("_retained_output_failures =", source)

    def test_accepted_lane_a_source_and_tests_are_byte_identical(self) -> None:
        expected = {
            LANE_A_PATH: "41e2fd1f23d812d8486ca82137ef23a7f22f4802f5ce866de69e3c0c8a39588d",
            LANE_A_TEST_PATH: "d3a681a7a094d5b3995369d407dc48a11d0149170199ccac93a4e3f827db2c10",
        }
        for path, digest in expected.items():
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest(), path)


if __name__ == "__main__":
    unittest.main()
