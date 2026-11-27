"""KPA-07B entrypoint qualification: isolated XDG, no actual GTK or outputs."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from space_weather_monitor import main
from space_weather_monitor.config import default_state
from space_weather_monitor.notification_persistence import EXPOSURE_KEY, Phase, ExposureRecord
from space_weather_monitor.runtime_bootstrap import RuntimeBootstrap, BootstrapError


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state_home = self.root / "state"
        self.path = self.state_home / "space-weather-monitor" / "state.json"
        self.path.parent.mkdir(parents=True)
        self.env = patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.state_home),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/isolated-test",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def call(self, *args):
        out, err = StringIO(), StringIO()
        with patch.object(sys, "argv", ["space-weather-monitor", *args]), redirect_stdout(out), redirect_stderr(err):
            rc = main.main()
        return rc, out.getvalue(), err.getvalue()

    def write(self, state):
        self.path.write_text(json.dumps(state))

    def fresh(self):
        self.assertEqual(self.call("--initialize-state")[0], 0)

    def digest(self):
        with RuntimeBootstrap(self.path, anchor=self.root) as boot:
            return boot.inspect().sha256

    def test_missing_status_does_not_initialize(self):
        rc, out, _ = self.call("--state-status")
        self.assertEqual(rc, 0)
        self.assertIn("missing", out)
        self.assertFalse(self.path.exists())

    def test_explicit_fresh_initialization_and_repeat_refusal(self):
        self.fresh()
        self.assertIsNone(json.loads(self.path.read_text())[EXPOSURE_KEY])
        original = self.path.read_bytes()
        self.assertNotEqual(self.call("--initialize-state")[0], 0)
        self.assertEqual(self.path.read_bytes(), original)

    def test_migration_and_abandonment_are_separate_confirmed_commands(self):
        state = default_state()
        state["initialized"] = True
        state["channels"]["notification"].update(episode=1, active=True)
        self.write(state)
        digest = self.digest()
        self.assertNotEqual(self.call("--migrate-state", digest)[0], 0)
        self.assertEqual(self.call("--migrate-state", digest, "--legacy-stopped")[0], 0)
        digest = self.digest()
        self.assertNotEqual(self.call("--abandon-exposure", digest)[0], 0)
        self.assertEqual(self.call("--abandon-exposure", digest, "--accept-residual-risk")[0], 0)
        final = json.loads(self.path.read_text())
        self.assertIsNone(final[EXPOSURE_KEY])
        self.assertTrue(final["channels"]["notification"]["active"])

    def test_conflicting_modes_do_not_mutate(self):
        for args in (("--initialize-state", "--state-status"),
                     ("--initialize-state", "--settings-smoke-test"),
                     ("--legacy-stopped",),
                     ("--abandon-exposure", "bad", "--accept-residual-risk"),
                     ("--diagnose", "--initialize-state")):
            with self.subTest(args=args):
                self.assertNotEqual(self.call(*args)[0], 0)
                self.assertFalse(self.path.exists())

    def test_missing_state_blocks_normal_application(self):
        with patch("space_weather_monitor.app.SpaceWeatherApplication") as app:
            rc, _, err = self.call()
            self.assertNotEqual(rc, 0)
            self.assertIn("missing", err)
            app.assert_not_called()

    def test_valid_state_holds_lock_across_application_run(self):
        self.fresh()
        def run(_argv):
            with self.assertRaises(BootstrapError):
                with RuntimeBootstrap(self.path, anchor=self.root):
                    pass
            return 0
        with patch("space_weather_monitor.app.SpaceWeatherApplication") as app:
            app.return_value.run.side_effect = run
            self.assertEqual(self.call()[0], 0)
            self.assertTrue(callable(app.call_args.kwargs["output_factory"]))
        with RuntimeBootstrap(self.path, anchor=self.root):
            pass

    def test_missing_bus_address_prevents_start_before_state_access(self):
        self.fresh()
        original = self.path.read_bytes()
        os.environ.pop("DBUS_SESSION_BUS_ADDRESS")
        with patch("space_weather_monitor.app.SpaceWeatherApplication") as app:
            rc, _, err = self.call()
            self.assertNotEqual(rc, 0)
            self.assertIn("session-bus", err)
            app.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_state_status_and_normal_refusal_preserve_bytes(self):
        self.path.write_text("{invalid")
        original = self.path.read_bytes()
        self.assertIn("invalid", self.call("--state-status")[1])
        with patch("space_weather_monitor.app.SpaceWeatherApplication") as app:
            self.assertNotEqual(self.call()[0], 0)
            app.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_competing_state_lock_refuses_normal_and_maintenance(self):
        self.fresh()
        with RuntimeBootstrap(self.path, anchor=self.root):
            with patch("space_weather_monitor.app.SpaceWeatherApplication") as app:
                self.assertNotEqual(self.call()[0], 0)
                self.assertNotEqual(self.call("--state-status")[0], 0)
                app.assert_not_called()

    def test_smokes_isolate_both_modes(self):
        for arg in ("--settings-smoke-test", "--shutdown-smoke-test"):
            with self.subTest(arg=arg):
                def run(_argv):
                    self.assertNotEqual(os.environ["XDG_STATE_HOME"], str(self.state_home))
                    path = Path(os.environ["XDG_STATE_HOME"]) / "space-weather-monitor" / "state.json"
                    self.assertIsNone(json.loads(path.read_text())[EXPOSURE_KEY])
                    return 0
                with patch("space_weather_monitor.app.SpaceWeatherApplication") as app:
                    app.return_value.run.side_effect = run
                    app.return_value.settings_smoke_test_passed = True
                    self.assertEqual(self.call(arg)[0], 0)
                self.assertEqual(os.environ["XDG_STATE_HOME"], str(self.state_home))
                self.assertFalse(self.path.exists())

    def test_maintenance_no_gtk_or_backend_launch_in_fresh_process(self):
        code = ("import sys; from space_weather_monitor.main import main; "
                "sys.argv=['swm','--state-status']; rc=main(); "
                "assert 'space_weather_monitor.app' not in sys.modules; "
                "assert 'space_weather_monitor.audio_executor' not in sys.modules; sys.exit(rc)")
        result = subprocess.run([sys.executable, "-B", "-c", code],
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("missing", result.stdout)


if __name__ == "__main__":
    unittest.main()
