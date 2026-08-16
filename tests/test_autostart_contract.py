from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from space_weather_monitor.autostart import (
    AUTOSTART_FILENAME,
    MANAGED_MARKER,
    AutostartConflictError,
    AutostartError,
    autostart_path,
    render_desktop_entry,
    synchronize_autostart,
)


class AutostartContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.launcher = self.root / "installed" / "space-weather-monitor"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.launcher.chmod(0o755)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_effective_xdg_root_and_rendering_are_deterministic(self) -> None:
        environment = {"XDG_CONFIG_HOME": str(self.root / "xdg config")}
        path = autostart_path(environment=environment)
        self.assertEqual(
            self.root / "xdg config" / "autostart" / AUTOSTART_FILENAME,
            path,
        )
        first = render_desktop_entry(self.launcher.resolve())
        second = render_desktop_entry(self.launcher.resolve())
        self.assertEqual(first, second)
        self.assertIn(MANAGED_MARKER, first)
        self.assertIn(f'Exec="{self.launcher.resolve()}"', first)
        self.assertNotIn("Kp-Index_candidate", first)

    def test_enable_and_disable_only_managed_entry(self) -> None:
        config_home = self.root / "config"
        path = synchronize_autostart(
            True,
            launcher=self.launcher,
            config_home=config_home,
        )
        self.assertTrue(path.exists())
        self.assertIn(MANAGED_MARKER, path.read_text(encoding="utf-8"))

        synchronize_autostart(False, config_home=config_home)
        self.assertFalse(path.exists())

    def test_foreign_conflict_is_preserved_and_enable_fails_visibly(self) -> None:
        config_home = self.root / "config"
        path = autostart_path(config_home=config_home)
        path.parent.mkdir(parents=True)
        foreign = "[Desktop Entry]\nName=Unrelated operator entry\n"
        path.write_text(foreign, encoding="utf-8")

        with self.assertRaises(AutostartConflictError):
            synchronize_autostart(
                True,
                launcher=self.launcher,
                config_home=config_home,
            )
        self.assertEqual(foreign, path.read_text(encoding="utf-8"))

        with self.assertRaises(AutostartConflictError):
            synchronize_autostart(False, config_home=config_home)
        self.assertEqual(foreign, path.read_text(encoding="utf-8"))

    def test_unresolved_launcher_fails_without_creating_entry(self) -> None:
        config_home = self.root / "config"
        with (
            patch("space_weather_monitor.autostart.shutil.which", return_value=None),
            self.assertRaises(AutostartError),
        ):
            synchronize_autostart(True, config_home=config_home)
        self.assertFalse(autostart_path(config_home=config_home).exists())

    def test_all_mutation_targets_remain_under_temporary_xdg_root(self) -> None:
        environment = {"XDG_CONFIG_HOME": str(self.root / "isolated-xdg")}
        path = synchronize_autostart(
            True,
            launcher=self.launcher,
            environment=environment,
        )
        self.assertTrue(path.is_relative_to(self.root))
        self.assertNotEqual(
            path,
            Path(os.path.expanduser("~/.config/autostart")) / AUTOSTART_FILENAME,
        )


if __name__ == "__main__":
    unittest.main()
