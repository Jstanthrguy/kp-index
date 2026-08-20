from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALL_PATH = ROOT / "install.sh"
UNINSTALL_PATH = ROOT / "uninstall.sh"


def heredoc_body(source: str, destination: str) -> str:
    pattern = re.compile(
        rf'^[ \t]*cat > "{re.escape(destination)}" <<EOF\n(.*?)\nEOF$',
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(source)
    if match is None:
        raise AssertionError(f"missing heredoc for {destination}")
    return match.group(1)


class HistoryPackagingContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.install_source = INSTALL_PATH.read_text(encoding="utf-8")
        cls.uninstall_source = UNINSTALL_PATH.read_text(encoding="utf-8")
        cls.history_launcher = heredoc_body(
            cls.install_source,
            "$BIN_DIR/kp-history-sidecar",
        )
        cls.operational_launcher = heredoc_body(
            cls.install_source,
            "$BIN_DIR/space-weather-monitor",
        )
        cls.history_desktop = heredoc_body(
            cls.install_source,
            "$APPLICATIONS_DIR/kp-history-sidecar.desktop",
        )
        cls.operational_desktop = heredoc_body(
            cls.install_source,
            "$APPLICATIONS_DIR/space-weather-monitor.desktop",
        )
        cls.operational_autostart = heredoc_body(
            cls.install_source,
            "$AUTOSTART_DIR/space-weather-monitor.desktop",
        )

    def test_install_creates_executable_history_launcher(self) -> None:
        self.assertIn("#!/usr/bin/env bash", self.history_launcher)
        self.assertIn(
            'chmod 0755 "$BIN_DIR/kp-history-sidecar"',
            self.install_source,
        )

    def test_history_launcher_targets_standalone_module(self) -> None:
        self.assertIn(
            "exec /usr/bin/python3 -m "
            'space_weather_monitor.history_sidecar "\\$@"',
            self.history_launcher,
        )
        self.assertIn('export PYTHONPATH="$APP_DIR"', self.history_launcher)

    def test_history_launcher_bypasses_operational_entrypoints(self) -> None:
        self.assertNotIn(
            'python3 -m space_weather_monitor "\\$@"',
            self.history_launcher,
        )
        self.assertNotIn("space_weather_monitor/main.py", self.history_launcher)
        self.assertNotIn("space_weather_monitor/__main__.py", self.history_launcher)

    def test_install_creates_independent_history_desktop_entry(self) -> None:
        self.assertIn("Type=Application", self.history_desktop)
        self.assertIn("Name=Kp History Viewer", self.history_desktop)
        self.assertIn("Terminal=false", self.history_desktop)
        self.assertIn("Categories=Utility;Science;", self.history_desktop)
        self.assertNotEqual(self.operational_desktop, self.history_desktop)

    def test_history_desktop_targets_history_launcher(self) -> None:
        self.assertIn("Exec=$BIN_DIR/kp-history-sidecar", self.history_desktop)
        self.assertNotIn("Exec=$BIN_DIR/space-weather-monitor", self.history_desktop)

    def test_install_introduces_no_history_autostart_entry(self) -> None:
        self.assertNotIn(
            '$AUTOSTART_DIR/kp-history-sidecar.desktop',
            self.install_source,
        )
        self.assertNotIn("kp-history-sidecar", self.operational_autostart)

    def test_uninstall_removes_history_command_launcher(self) -> None:
        self.assertIn(
            'rm -f -- "$HOME/.local/bin/kp-history-sidecar"',
            self.uninstall_source,
        )

    def test_uninstall_removes_history_desktop_launcher(self) -> None:
        self.assertIn(
            'rm -f -- "${XDG_DATA_HOME:-"$HOME/.local/share"}'
            '/applications/kp-history-sidecar.desktop"',
            self.uninstall_source,
        )

    def test_operational_command_launcher_identity_remains_intact(self) -> None:
        self.assertIn(
            'exec /usr/bin/python3 -m space_weather_monitor "\\$@"',
            self.operational_launcher,
        )
        self.assertIn(
            'chmod 0755 "$BIN_DIR/space-weather-monitor"',
            self.install_source,
        )

    def test_operational_desktop_launcher_identity_remains_intact(self) -> None:
        self.assertIn("Name=Space Weather Monitor", self.operational_desktop)
        self.assertIn(
            "Exec=$BIN_DIR/space-weather-monitor",
            self.operational_desktop,
        )

    def test_operational_autostart_identity_remains_intact(self) -> None:
        self.assertIn("Name=Space Weather Monitor", self.operational_autostart)
        self.assertIn(
            "Exec=$BIN_DIR/space-weather-monitor",
            self.operational_autostart,
        )
        self.assertIn(
            '"$AUTOSTART_DIR/space-weather-monitor.desktop"',
            self.install_source,
        )

    def test_install_preserves_whole_package_copy_model(self) -> None:
        self.assertIn(
            'cp -a -- "$ROOT/space_weather_monitor" "$APP_DIR/"',
            self.install_source,
        )
        copied_sources = re.findall(
            r'^cp\b[^\n]*space_weather_monitor/[^\n]*$',
            self.install_source,
            re.MULTILINE,
        )
        self.assertEqual([], copied_sources)


if __name__ == "__main__":
    unittest.main()
