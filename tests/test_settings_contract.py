from __future__ import annotations

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from space_weather_monitor.config import DEFAULT_CONFIG, load_config, save_config


ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "space_weather_monitor" / "app.py"
MAIN_PATH = ROOT / "space_weather_monitor" / "main.py"


class SettingsContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = APP_PATH.read_text(encoding="utf-8")
        cls.main_source = MAIN_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        start = cls.source.index("class SettingsDialog")
        end = cls.source.index("\n\nclass DetailsDialog", start)
        cls.settings_source = cls.source[start:end]

    def test_settings_do_not_disable_dependent_values(self) -> None:
        self.assertNotIn("def _wire_sensitivity", self.settings_source)
        self.assertNotIn('set_sensitive(notifications.get_active())', self.settings_source)
        self.assertNotIn('set_sensitive(speech.get_active())', self.settings_source)
        self.assertNotIn('set_sensitive(quiet_enabled)', self.settings_source)
        self.assertIn("control.set_sensitive(True)", self.settings_source)

    def test_visible_controls_are_explicitly_editable_and_focusable(self) -> None:
        self.assertIn("control.set_can_focus(True)", self.settings_source)
        self.assertIn('hasattr(control, "set_editable")', self.settings_source)
        self.assertIn("control.set_editable(True)", self.settings_source)

    def test_apply_and_save_are_distinct_responses(self) -> None:
        self.assertIn('self.add_button("Apply", Gtk.ResponseType.APPLY)', self.settings_source)
        self.assertIn('self.add_button("Save", Gtk.ResponseType.OK)', self.settings_source)
        self.assertIn("Gtk.ResponseType.APPLY, Gtk.ResponseType.OK", self.source)
        self.assertIn("dialog.mark_applied(self.config)", self.source)

    def test_settings_smoke_test_is_isolated_and_available(self) -> None:
        self.assertIn('"--settings-smoke-test"', self.main_source)
        self.assertIn("TemporaryDirectory", self.main_source)
        self.assertIn('os.environ[name] = path', self.main_source)
        self.assertIn("SpaceWeatherMonitor.SettingsSmoke", self.source)
        self.assertIn("SETTINGS_SMOKE_TEST=CONTROLS_PASS", self.source)
        self.assertIn("SETTINGS_SMOKE_TEST=PERSISTENCE_PASS", self.source)
        self.assertIn("SETTINGS_SMOKE_TEST=PASS", self.source)

    def test_all_user_facing_control_keys_exist_in_defaults(self) -> None:
        class_node = next(
            node for node in self.tree.body
            if isinstance(node, ast.ClassDef) and node.name == "SettingsDialog"
        )
        keys: set[str] = set()
        for node in ast.walk(class_node):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in {"_threshold_combo", "_spin", "_check", "_text"}:
                continue
            if len(node.args) < 4:
                continue
            key_node = node.args[3]
            if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                keys.add(key_node.value)
        self.assertTrue(keys)
        self.assertEqual([], sorted(keys - set(DEFAULT_CONFIG)))

    def test_config_round_trip_preserves_editable_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            old_config = os.environ.get("XDG_CONFIG_HOME")
            old_state = os.environ.get("XDG_STATE_HOME")
            os.environ["XDG_CONFIG_HOME"] = str(Path(temp_dir) / "config")
            os.environ["XDG_STATE_HOME"] = str(Path(temp_dir) / "state")
            try:
                config = dict(DEFAULT_CONFIG)
                config.update(
                    {
                        "visual_threshold": 3.0,
                        "notifications_enabled": False,
                        "notification_threshold": 4.0,
                        "speech_enabled": True,
                        "speech_threshold": 5.0,
                        "speech_rate": 20,
                        "official_watch_notifications": True,
                        "quiet_hours_enabled": True,
                        "quiet_hours_start": "21:30",
                        "quiet_hours_end": "06:15",
                        "poll_interval_seconds": 90,
                        "network_timeout_seconds": 15,
                    }
                )
                save_config(config)
                reloaded = load_config()
                for key, value in config.items():
                    self.assertEqual(value, reloaded[key], key)
                path = Path(os.environ["XDG_CONFIG_HOME"]) / "space-weather-monitor" / "config.json"
                parsed = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(20, parsed["speech_rate"])
                self.assertEqual(15, parsed["network_timeout_seconds"])
            finally:
                if old_config is None:
                    os.environ.pop("XDG_CONFIG_HOME", None)
                else:
                    os.environ["XDG_CONFIG_HOME"] = old_config
                if old_state is None:
                    os.environ.pop("XDG_STATE_HOME", None)
                else:
                    os.environ["XDG_STATE_HOME"] = old_state

    def test_startup_settings_round_trip_independently(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": str(Path(temp_dir) / "config")},
            ):
                for autostart, hidden in (
                    (False, False),
                    (False, True),
                    (True, False),
                    (True, True),
                ):
                    with self.subTest(autostart=autostart, hidden=hidden):
                        config = dict(DEFAULT_CONFIG)
                        config["autostart_enabled"] = autostart
                        config["start_hidden_in_panel"] = hidden
                        save_config(config)
                        loaded = load_config()
                        self.assertIs(autostart, loaded["autostart_enabled"])
                        self.assertIs(hidden, loaded["start_hidden_in_panel"])

    def test_legacy_launch_minimized_migrates_only_without_new_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_root = Path(temp_dir) / "config"
            path = config_root / "space-weather-monitor" / "config.json"
            path.parent.mkdir(parents=True)
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_root)}):
                path.write_text(
                    json.dumps({"launch_minimized": True}),
                    encoding="utf-8",
                )
                self.assertTrue(load_config()["start_hidden_in_panel"])

                path.write_text(
                    json.dumps(
                        {
                            "launch_minimized": True,
                            "start_hidden_in_panel": False,
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertFalse(load_config()["start_hidden_in_panel"])

    def test_settings_source_uses_new_operator_terminology_only(self) -> None:
        self.assertIn("Start Kp Index automatically when I log in", self.settings_source)
        self.assertIn("Start hidden in panel", self.settings_source)
        self.assertNotIn("Launch minimized", self.settings_source)


if __name__ == "__main__":
    unittest.main()
