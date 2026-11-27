from __future__ import annotations

import ast
import hashlib
import json
import os
import tempfile
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, is_dataclass
from pathlib import Path

import space_weather_monitor.appearance as appearance
from space_weather_monitor.appearance import (
    ALLOWED_GRADIENT_STRENGTHS,
    ALLOWED_PALETTES,
    AppearanceState,
    build_appearance_state,
)
from space_weather_monitor.config import DEFAULT_CONFIG, load_config, validate_config


ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "space_weather_monitor" / "app.py"
VIEW_PATH = ROOT / "space_weather_monitor" / "landing_page_view.py"
APPEARANCE_PATH = ROOT / "space_weather_monitor" / "appearance.py"
CONFIG_PATH = ROOT / "space_weather_monitor" / "config.py"
LANE_A_PATH = ROOT / "space_weather_monitor" / "landing_page.py"
LANE_A_TEST_PATH = ROOT / "tests" / "test_landing_page.py"
LANE_B_TEST_PATH = ROOT / "tests" / "test_landing_page_view_contract.py"

EXPECTED_KEYS = {
    "appearance_palette",
    "hero_gradient_strength",
    "reduced_visual_effects",
}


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


def source_segment(source: str, node: ast.AST) -> str:
    return ast.get_source_segment(source, node) or ""


def imported_modules(tree: ast.AST) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


class AppearanceStateTests(unittest.TestCase):
    def test_exact_default_keys_and_values(self) -> None:
        actual = {
            key: value
            for key, value in DEFAULT_CONFIG.items()
            if key.startswith("appearance_")
            or key in {"hero_gradient_strength", "reduced_visual_effects"}
        }
        self.assertEqual(
            {
                "appearance_palette": "operational",
                "hero_gradient_strength": "standard",
                "reduced_visual_effects": False,
            },
            actual,
        )

    def test_exact_allowed_palette_values(self) -> None:
        self.assertEqual(
            {"operational", "high_contrast", "low_light"},
            set(ALLOWED_PALETTES),
        )

    def test_exact_allowed_gradient_values(self) -> None:
        self.assertEqual(
            {"subtle", "standard", "strong"},
            set(ALLOWED_GRADIENT_STRENGTHS),
        )

    def test_reduced_effects_default_is_strict_boolean(self) -> None:
        value = DEFAULT_CONFIG["reduced_visual_effects"]
        self.assertIs(type(value), bool)
        self.assertFalse(value)

    def test_default_appearance_reference_state(self) -> None:
        state = build_appearance_state({})
        self.assertEqual("operational", state.palette)
        self.assertEqual("standard", state.gradient_strength)
        self.assertFalse(state.reduced_visual_effects)

    def test_appearance_state_is_frozen(self) -> None:
        state = build_appearance_state({})
        self.assertTrue(is_dataclass(AppearanceState))
        self.assertTrue(AppearanceState.__dataclass_params__.frozen)
        with self.assertRaises(FrozenInstanceError):
            state.palette = "low_light"

    def test_builder_is_deterministic(self) -> None:
        config = {
            "appearance_palette": "high_contrast",
            "hero_gradient_strength": "strong",
            "reduced_visual_effects": True,
        }
        self.assertEqual(
            build_appearance_state(config),
            build_appearance_state(deepcopy(config)),
        )

    def test_builder_does_not_mutate_input_mapping(self) -> None:
        config = {
            "appearance_palette": "low_light",
            "hero_gradient_strength": "subtle",
            "reduced_visual_effects": False,
            "unrelated": [1, 2, 3],
        }
        before = deepcopy(config)
        build_appearance_state(config)
        self.assertEqual(before, config)

    def test_legacy_config_falls_back_to_defaults(self) -> None:
        state = build_appearance_state({"poll_interval_seconds": 90})
        self.assertEqual(build_appearance_state({}), state)

    def test_invalid_palette_falls_back_deterministically(self) -> None:
        state = build_appearance_state({"appearance_palette": "neon"})
        self.assertEqual("operational", state.palette)

    def test_invalid_gradient_falls_back_deterministically(self) -> None:
        state = build_appearance_state({"hero_gradient_strength": "maximum"})
        self.assertEqual("standard", state.gradient_strength)

    def test_non_boolean_reduced_value_falls_back_false(self) -> None:
        for value in ("false", "true", 0, 1, None, [], {}):
            with self.subTest(value=value):
                state = build_appearance_state({"reduced_visual_effects": value})
                self.assertFalse(state.reduced_visual_effects)

    def test_settings_validation_rejects_invalid_enums(self) -> None:
        for key, value in (
            ("appearance_palette", "neon"),
            ("hero_gradient_strength", "maximum"),
        ):
            config = deepcopy(DEFAULT_CONFIG)
            config[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                validate_config(config)

    def test_settings_validation_rejects_string_boolean(self) -> None:
        config = deepcopy(DEFAULT_CONFIG)
        config["reduced_visual_effects"] = "false"
        with self.assertRaisesRegex(ValueError, "must be a boolean"):
            validate_config(config)

    def test_external_invalid_values_fall_back_without_rewriting_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_home = Path(temp_dir) / "config"
            path = config_home / "space-weather-monitor" / "config.json"
            path.parent.mkdir(parents=True)
            raw = {
                "poll_interval_seconds": 90,
                "appearance_palette": "neon",
                "hero_gradient_strength": "maximum",
                "reduced_visual_effects": "false",
            }
            path.write_text(json.dumps(raw), encoding="utf-8")
            old = os.environ.get("XDG_CONFIG_HOME")
            os.environ["XDG_CONFIG_HOME"] = str(config_home)
            try:
                loaded = load_config()
            finally:
                if old is None:
                    os.environ.pop("XDG_CONFIG_HOME", None)
                else:
                    os.environ["XDG_CONFIG_HOME"] = old
            self.assertEqual(90, loaded["poll_interval_seconds"])
            self.assertEqual("operational", loaded["appearance_palette"])
            self.assertEqual("standard", loaded["hero_gradient_strength"])
            self.assertFalse(loaded["reduced_visual_effects"])
            self.assertEqual(raw, json.loads(path.read_text(encoding="utf-8")))

    def test_presets_have_distinct_neutral_surfaces(self) -> None:
        states = {
            name: build_appearance_state({"appearance_palette": name})
            for name in ALLOWED_PALETTES
        }
        for field in (
            "window_background",
            "card_background",
            "inset_background",
            "border",
        ):
            self.assertEqual(3, len({getattr(state, field) for state in states.values()}))

    def test_standard_preserves_lane_b_blend_ratios(self) -> None:
        state = build_appearance_state({"hero_gradient_strength": "standard"})
        self.assertEqual((0.68, 0.84), (
            state.hero_blend_ratio_start,
            state.hero_blend_ratio_end,
        ))

    def test_gradient_ratios_are_bounded_and_ordered(self) -> None:
        ratios = {
            name: build_appearance_state({"hero_gradient_strength": name})
            for name in ALLOWED_GRADIENT_STRENGTHS
        }
        for state in ratios.values():
            self.assertLess(state.hero_blend_ratio_start, state.hero_blend_ratio_end)
            self.assertGreaterEqual(state.hero_blend_ratio_start, 0.0)
            self.assertLessEqual(state.hero_blend_ratio_end, 1.0)
        self.assertGreater(
            ratios["subtle"].hero_blend_ratio_start,
            ratios["standard"].hero_blend_ratio_start,
        )
        self.assertGreater(
            ratios["standard"].hero_blend_ratio_start,
            ratios["strong"].hero_blend_ratio_start,
        )

    def test_reduced_effects_retains_saved_gradient_strength(self) -> None:
        state = build_appearance_state(
            {
                "hero_gradient_strength": "strong",
                "reduced_visual_effects": True,
            }
        )
        self.assertEqual("strong", state.gradient_strength)
        self.assertTrue(state.reduced_visual_effects)

    def test_appearance_module_imports_no_gtk_or_authority_modules(self) -> None:
        tree = ast.parse(APPEARANCE_PATH.read_text(encoding="utf-8"))
        imports = imported_modules(tree)
        forbidden = {
            "gi",
            "Gtk",
            "space_weather_monitor.models",
            "space_weather_monitor.landing_page",
            "space_weather_monitor.noaa_client",
            "space_weather_monitor.alert_engine",
            "space_weather_monitor.notifiers",
        }
        self.assertTrue(forbidden.isdisjoint(imports), imports & forbidden)

    def test_appearance_module_has_no_io_clock_threads_or_kp_state(self) -> None:
        source = APPEARANCE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imports = imported_modules(tree)
        self.assertTrue({"os", "pathlib", "json", "threading", "time"}.isdisjoint(imports))
        for forbidden in ("snapshot", "LandingPageState", "current_kp", "hold_kp"):
            self.assertNotIn(forbidden, source)


class AppearanceIntegrationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app_source = APP_PATH.read_text(encoding="utf-8")
        cls.view_source = VIEW_PATH.read_text(encoding="utf-8")
        cls.app_tree = ast.parse(cls.app_source)
        cls.view_tree = ast.parse(cls.view_source)
        cls.settings = class_node(cls.app_tree, "SettingsDialog")
        cls.monitor = class_node(cls.app_tree, "MonitorWindow")
        cls.view = class_node(cls.view_tree, "LandingPageView")

    def test_app_constructs_one_appearance_tab(self) -> None:
        self.assertEqual(1, self.app_source.count('self._new_tab(self.notebook, "Appearance")'))

    def test_appearance_tab_has_exact_three_controls(self) -> None:
        settings_source = source_segment(self.app_source, self.settings)
        for label in (
            '"Palette"',
            '"Hero gradient"',
            '"Reduced visual effects (use a flat hero surface)"',
        ):
            self.assertIn(label, settings_source)
        self.assertIn("APPEARANCE_PALETTE_KEY", settings_source)
        self.assertIn("HERO_GRADIENT_STRENGTH_KEY", settings_source)
        self.assertIn("REDUCED_VISUAL_EFFECTS_KEY", settings_source)

    def test_selection_values_are_bounded(self) -> None:
        self.assertEqual(
            (
                ("operational", "Operational"),
                ("high_contrast", "High contrast"),
                ("low_light", "Low light"),
            ),
            appearance.PALETTE_CHOICES,
        )
        self.assertEqual(
            (("subtle", "Subtle"), ("standard", "Standard"), ("strong", "Strong")),
            appearance.GRADIENT_CHOICES,
        )

    def test_no_free_form_appearance_or_color_control_is_added(self) -> None:
        settings_source = source_segment(self.app_source, self.settings)
        for forbidden in (
            "ColorChooser",
            "custom CSS",
            "Custom CSS",
            "hexadecimal",
            "RGB",
        ):
            self.assertNotIn(forbidden, settings_source)

    def test_apply_rebuilds_and_activates_appearance(self) -> None:
        method = method_node(self.monitor, "_apply_settings")
        source = source_segment(self.app_source, method)
        ordered = (
            "save_config(updated)",
            "self.config = load_config()",
            "self.appearance_state = build_appearance_state(self.config)",
            "self.landing_page_view.set_appearance(self.appearance_state)",
        )
        positions = [source.index(fragment) for fragment in ordered]
        self.assertEqual(sorted(positions), positions)

    def test_apply_does_not_trigger_network_refresh(self) -> None:
        source = source_segment(
            self.app_source,
            method_node(self.monitor, "_apply_settings"),
        )
        for forbidden in ("self.refresh(", "fetch_snapshot", "_poll_worker", "idle_add"):
            self.assertNotIn(forbidden, source)

    def test_save_still_closes_after_success(self) -> None:
        source = source_segment(
            self.app_source,
            method_node(self.monitor, "_open_settings"),
        )
        self.assertIn("Gtk.ResponseType.OK", source)
        self.assertIn("dialog.mark_applied(self.config)", source)
        self.assertIn("if response == Gtk.ResponseType.OK", source)

    def test_cancel_or_close_does_not_apply(self) -> None:
        source = source_segment(
            self.app_source,
            method_node(self.monitor, "_open_settings"),
        )
        exit_position = source.index("if response not in")
        apply_position = source.index("self._apply_settings(updated)")
        self.assertLess(exit_position, apply_position)

    def test_settings_smoke_covers_controls_apply_persistence_and_reopen(self) -> None:
        smoke = source_segment(
            self.app_source,
            method_node(class_node(self.app_tree, "SpaceWeatherApplication"), "_exercise_settings_smoke_test"),
        )
        for fragment in (
            '"Appearance" not in tab_names',
            "PALETTE_CHOICES",
            "GRADIENT_CHOICES",
            "reduced_control.set_active(False)",
            "reduced_control.set_active(True)",
            "window._apply_settings(updated)",
            "appearance Apply triggered a network refresh",
            "reopened = SettingsDialog(window, reloaded)",
        ):
            self.assertIn(fragment, smoke)

    def test_view_consumes_completed_appearance_state(self) -> None:
        initializer = method_node(self.view, "__init__")
        annotation = ast.unparse(initializer.args.args[2].annotation)
        self.assertEqual("AppearanceState | None", annotation)
        setter = method_node(self.view, "set_appearance")
        self.assertEqual(
            "AppearanceState",
            ast.unparse(setter.args.args[1].annotation),
        )

    def test_view_does_not_consume_full_config_mapping(self) -> None:
        self.assertNotIn("DEFAULT_CONFIG", self.view_source)
        self.assertNotIn("load_config", self.view_source)
        self.assertNotIn("save_config", self.view_source)
        self.assertNotIn("Mapping[", self.view_source)

    def test_hero_treatment_uses_only_primary_color_and_appearance(self) -> None:
        treatment = source_segment(
            self.view_source,
            method_node(self.view, "_update_hero_treatment"),
        )
        self.assertIn("primary_color", treatment)
        self.assertNotIn("state.hero.value", treatment)
        self.assertNotIn("kp_class", treatment)
        self.assertNotIn("kp_to_g_level", treatment)

    def test_hold_does_not_affect_hero_treatment(self) -> None:
        treatment = source_segment(
            self.view_source,
            method_node(self.view, "_update_hero_treatment"),
        )
        self.assertNotIn("hold", treatment.lower())

    def test_reduced_effects_precedes_gradient_in_view(self) -> None:
        treatment = source_segment(
            self.view_source,
            method_node(self.view, "_update_hero_treatment"),
        )
        self.assertLess(
            treatment.index("if appearance.reduced_visual_effects"),
            treatment.index("linear-gradient"),
        )
        self.assertIn("background-image: none", treatment)

    def test_static_provider_is_reloaded_not_recreated(self) -> None:
        initializer = source_segment(
            self.view_source,
            method_node(self.view, "__init__"),
        )
        setter = source_segment(
            self.view_source,
            method_node(self.view, "set_appearance"),
        )
        self.assertEqual(2, initializer.count("Gtk.CssProvider()"))
        self.assertIn("self._base_provider.load_from_data", setter)
        self.assertNotIn("Gtk.CssProvider()", setter)
        self.assertNotIn("add_provider_for_screen", setter)

    def test_dynamic_provider_is_reloaded_not_recreated(self) -> None:
        treatment = source_segment(
            self.view_source,
            method_node(self.view, "_update_hero_treatment"),
        )
        self.assertIn("self._hero_provider.load_from_data", treatment)
        self.assertNotIn("Gtk.CssProvider()", treatment)
        self.assertNotIn("add_provider_for_screen", treatment)

    def test_repeated_appearance_application_is_idempotent(self) -> None:
        setter = source_segment(
            self.view_source,
            method_node(self.view, "set_appearance"),
        )
        self.assertIn("if appearance_state == self._appearance_state", setter)
        self.assertIn("return", setter)
        self.assertNotIn(".connect(", setter)
        self.assertNotIn("pack_start", setter)

    def test_lifecycle_ownership_remains_in_monitor_window(self) -> None:
        monitor_methods = {
            node.name for node in self.monitor.body if isinstance(node, ast.FunctionDef)
        }
        view_methods = {
            node.name for node in self.view.body if isinstance(node, ast.FunctionDef)
        }
        required = {
            "_schedule_timer",
            "_initial_refresh",
            "_poll_timer_tick",
            "refresh",
            "_poll_worker",
            "_apply_snapshot",
            "_prepare_shutdown",
            "request_shutdown",
        }
        self.assertTrue(required.issubset(monitor_methods))
        self.assertTrue(required.isdisjoint(view_methods))

    def test_lane_a_source_and_tests_are_byte_identical(self) -> None:
        expected = {
            LANE_A_PATH: "41e2fd1f23d812d8486ca82137ef23a7f22f4802f5ce866de69e3c0c8a39588d",
            LANE_A_TEST_PATH: "d3a681a7a094d5b3995369d407dc48a11d0149170199ccac93a4e3f827db2c10",
        }
        for path, digest in expected.items():
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest(), path)

    def test_lane_b_focused_test_is_byte_identical(self) -> None:
        self.assertEqual(
            "d502f015ca9271cffb38ace1e33afdb21a7e9e310f87788e81c6a9de659ece1d",
            hashlib.sha256(LANE_B_TEST_PATH.read_bytes()).hexdigest(),
        )

    def test_authorized_sources_have_no_installed_write_target(self) -> None:
        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (APP_PATH, VIEW_PATH, APPEARANCE_PATH, CONFIG_PATH)
        )
        protected_fragments = (
            ".local/share/space-weather-monitor",
            ".local/bin/space-weather-monitor",
            ".local/share/applications/space-weather-monitor.desktop",
        )
        for fragment in protected_fragments:
            self.assertNotIn(fragment, combined)


if __name__ == "__main__":
    unittest.main()
