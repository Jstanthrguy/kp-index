"""KPA-07A: isolated filesystem and process-lifetime admission."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from space_weather_monitor.config import default_state
from space_weather_monitor.notification_persistence import (
    EXPOSURE_KEY, DurableStateStore, ExposureRecord, LoadStatus, Phase,
    SaveResult, SaveStatus,
)
from space_weather_monitor.runtime_bootstrap import RuntimeBootstrap, BootstrapError


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "state.json"

    def boot(self):
        return RuntimeBootstrap(self.path, anchor=self.root)

    def write(self, state):
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def state(self, *, phase=None, active=True):
        state = default_state()
        state["initialized"] = True
        state["last_kp"] = 6.0
        state["last_kp_time"] = "2026-11-27T00:00:00+00:00"
        state["muted_until"] = "2026-11-27T03:00:00+00:00"
        state["seen_alert_keys"] = ["old-key"]
        state["channels"]["notification"].update(
            episode=2, active=active, highest_notified_class=6,
            acknowledged=True, last_escalation_attempt_class=7,
            delivery_uncertain_episode=2)
        state["channels"]["speech"]["active"] = True
        state[EXPOSURE_KEY] = ExposureRecord(2, phase).to_json() if phase else None
        return state

    def test_missing_needs_explicit_fresh_initialization(self):
        with self.boot() as b:
            self.assertIs(b.inspect().status, LoadStatus.MISSING)
            with self.assertRaises(BootstrapError):
                b.open_journal()
            self.assertFalse(self.path.exists())
            b.initialize_fresh(confirmed=True)
            j = b.open_journal()
            self.assertEqual(j.state, dict(default_state(), **{EXPOSURE_KEY: None}))
            with self.assertRaises(BootstrapError):
                b.open_journal()

    def test_fresh_refuses_existing_state(self):
        state = self.state()
        self.write(state)
        with self.boot() as b:
            with self.assertRaises(BootstrapError):
                b.initialize_fresh(confirmed=True)
        self.assertEqual(json.loads(self.path.read_text()), state)

    def test_legacy_migration_explicit_and_preserves_state(self):
        state = self.state()
        del state[EXPOSURE_KEY]
        state["unknown_future_key"] = {"retain": 1}
        self.write(state)
        original = self.path.read_bytes()
        with self.boot() as b:
            admission = b.inspect()
            self.assertIs(admission.status, LoadStatus.LEGACY)
            with self.assertRaises(BootstrapError):
                b.open_journal()
            with self.assertRaises(BootstrapError):
                b.migrate_legacy(admission.sha256, legacy_stopped=False)
            self.assertEqual(self.path.read_bytes(), original)
            b.migrate_legacy(admission.sha256, legacy_stopped=True)
            j = b.open_journal()
            expected = deepcopy(state)
            expected[EXPOSURE_KEY] = ExposureRecord(2, Phase.UNRESOLVED).to_json()
            self.assertEqual(j.state, expected)

    def test_pre_i2_active_channel_receives_existing_lifetime_identity(self):
        state = default_state()
        state["initialized"] = True
        channel = state["channels"]["notification"]
        channel["active"] = True
        for key in ("episode", "highest_notified_class", "last_escalation_attempt_class",
                    "acknowledged", "delivery_uncertain_episode"):
            del channel[key]
        self.write(state)
        with self.boot() as b:
            b.migrate_legacy(b.inspect().sha256, legacy_stopped=True)
            j = b.open_journal()
            self.assertEqual(j.state["channels"]["notification"]["episode"], 1)
            self.assertEqual(j.exposure, ExposureRecord(1, Phase.UNRESOLVED))
            self.assertTrue(j.state["channels"]["notification"]["active"])

    def test_legacy_inactive_prior_episode_conservatively_fenced(self):
        state = self.state(active=False)
        del state[EXPOSURE_KEY]
        self.write(state)
        with self.boot() as b:
            b.migrate_legacy(b.inspect().sha256, legacy_stopped=True)
            self.assertEqual(b.open_journal().exposure, ExposureRecord(2, Phase.UNRESOLVED))

    def test_stale_migration_digest_rejected(self):
        state = default_state()
        self.write(state)
        with self.boot() as b:
            digest = b.inspect().sha256
            self.path.write_text(json.dumps(state, indent=2))
            with self.assertRaises(BootstrapError):
                b.migrate_legacy(digest, legacy_stopped=True)
            self.assertIs(b.inspect().status, LoadStatus.LEGACY)

    def test_restart_converts_live_and_pending_durably(self):
        for phase in (Phase.LIVE, Phase.PENDING, Phase.UNRESOLVED):
            with self.subTest(phase=phase):
                self.write(self.state(phase=phase))
                with self.boot() as b:
                    j = b.open_journal()
                    self.assertFalse(j.dirty)
                    self.assertEqual(j.exposure, ExposureRecord(2, Phase.UNRESOLVED))
                    self.assertEqual(json.loads(self.path.read_text())[EXPOSURE_KEY],
                                     j.exposure.to_json())

    def test_abandonment_preserves_recognition_and_ack(self):
        state = self.state(phase=Phase.LIVE)
        self.write(state)
        with self.boot() as b:
            admission = b.inspect()
            with self.assertRaises(BootstrapError):
                b.abandon(admission.sha256, confirmed=False)
            b.abandon(admission.sha256, confirmed=True)
            j = b.open_journal()
            expected = deepcopy(state)
            expected[EXPOSURE_KEY] = None
            expected["channels"]["notification"]["delivery_uncertain_episode"] = None
            actual = j.state
            record = actual.pop("kp_notification_abandonment")
            self.assertEqual(actual, expected)
            self.assertEqual(record["source_sha256"], admission.sha256)
            self.assertEqual(record["exposure"], state[EXPOSURE_KEY])
            self.assertEqual(record["uncertain_episode"], 2)
            self.assertEqual(record["decision"], "operator_abandonment")

    def test_abandonment_without_exposure_or_uncertainty_refused(self):
        state = dict(default_state(), **{EXPOSURE_KEY: None})
        self.write(state)
        with self.boot() as b:
            with self.assertRaises(BootstrapError):
                b.abandon(b.inspect().sha256, confirmed=True)

    def test_abandonment_after_journal_issued_refused(self):
        self.write(self.state(phase=Phase.UNRESOLVED))
        with self.boot() as b:
            digest = b.inspect().sha256
            b.open_journal()
            with self.assertRaises(BootstrapError):
                b.abandon(digest, confirmed=True)

    def test_corrupt_and_semantically_invalid_state_preserved(self):
        cases = ["{", '{"channels":{},"channels":{}}']
        invalid = self.state()
        invalid["seen_alert_keys"] = [{}]
        cases.append(json.dumps(invalid))
        invalid = self.state()
        invalid["channels"]["speech"]["below_since"] = "bad date"
        cases.append(json.dumps(invalid))
        for raw in cases:
            with self.subTest(raw=raw):
                self.path.write_text(raw)
                with self.boot() as b:
                    self.assertIs(b.inspect().status, LoadStatus.INVALID)
                    with self.assertRaises(BootstrapError):
                        b.open_journal()
                    with self.assertRaises(BootstrapError):
                        b.initialize_fresh(confirmed=True)
                    self.assertEqual(self.path.read_text(), raw)

    def test_commit_failure_blocks_admission_for_bootstrap_lifetime(self):
        self.write(self.state(phase=Phase.LIVE))
        with self.boot() as b:
            with patch.object(DurableStateStore, "commit",
                              return_value=SaveResult(SaveStatus.UNCERTAIN, "fsync")):
                with self.assertRaises(BootstrapError):
                    b.open_journal()
            with self.assertRaises(BootstrapError):
                b.open_journal()

    def test_cross_process_lock_and_release(self):
        child_code = (
            "import sys; from space_weather_monitor.runtime_bootstrap import RuntimeBootstrap, BootstrapError; "
            "b=RuntimeBootstrap(sys.argv[1], anchor=sys.argv[2]); "
            "b.__enter__(); print('ACQUIRED', flush=True); b.__exit__(None,None,None)"
        )
        def child():
            return subprocess.run([sys.executable, "-B", "-c", child_code,
                                   str(self.path), str(self.root)],
                                  capture_output=True, text=True, timeout=3)
        with self.boot() as b:
            result = child()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("locked", result.stderr)
            with self.assertRaises(BootstrapError):
                with self.boot():
                    pass
        result = child()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ACQUIRED", result.stdout)

    def test_lock_released_after_abrupt_process_exit(self):
        code = ("import os,sys; from space_weather_monitor.runtime_bootstrap import RuntimeBootstrap; "
                "b=RuntimeBootstrap(sys.argv[1],anchor=sys.argv[2]); b.__enter__(); os._exit(0)")
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.path),
                                 str(self.root)], timeout=3)
        self.assertEqual(result.returncode, 0)
        with self.boot() as b:
            self.assertIs(b.inspect().status, LoadStatus.MISSING)

    def test_symlink_and_hardlink_state_refused(self):
        other = self.root / "other"
        other.write_text("preserve")
        for link in (os.symlink, os.link):
            link(other, self.path)
            with self.assertRaises(BootstrapError):
                with self.boot():
                    pass
            self.path.unlink()
        self.assertEqual(other.read_text(), "preserve")

    def test_lock_symlink_not_followed(self):
        other = self.root / "other"
        other.write_text("preserve")
        (self.root / "state.json.lock").symlink_to(other)
        with self.assertRaises(BootstrapError):
            with self.boot():
                pass
        self.assertEqual(other.read_text(), "preserve")

    def test_abandonment_stale_digest_refused(self):
        self.write(self.state(phase=Phase.UNRESOLVED))
        with self.boot() as b:
            digest = b.inspect().sha256
            current = self.state(phase=Phase.UNRESOLVED)
            current["seen_alert_keys"].append("new-key")
            self.write(current)
            with self.assertRaises(BootstrapError):
                b.abandon(digest, confirmed=True)
            self.assertEqual(json.loads(self.path.read_text()), current)

    def test_uncertainty_only_can_be_explicitly_abandoned(self):
        state = self.state()
        self.write(state)
        with self.boot() as b:
            info = b.inspect()
            self.assertIsNone(info.exposure)
            self.assertEqual(info.uncertain_episode, 2)
            b.abandon(info.sha256, confirmed=True)
            j = b.open_journal()
            self.assertIsNone(j.exposure)
            self.assertIsNone(j.state["channels"]["notification"]["delivery_uncertain_episode"])
            self.assertTrue(j.state["channels"]["notification"]["acknowledged"])

    def test_io_failure_is_not_fresh_initialization(self):
        self.write(self.state())
        original = self.path.read_bytes()
        with self.boot() as b:
            with patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
                self.assertIs(b.inspect().status, LoadStatus.IO_ERROR)
                with self.assertRaises(BootstrapError):
                    b.initialize_fresh(confirmed=True)
            self.assertEqual(self.path.read_bytes(), original)

    def test_legacy_missing_defaults_only_no_repair_of_invalid_fields(self):
        state = default_state()
        state["channels"]["speech"]["active"] = "true"
        self.write(state)
        original = self.path.read_bytes()
        with self.boot() as b:
            info = b.inspect()
            self.assertIs(info.status, LoadStatus.INVALID)
            with self.assertRaises(BootstrapError):
                b.migrate_legacy(info.sha256, legacy_stopped=True)
            self.assertEqual(self.path.read_bytes(), original)

    def test_replaced_lock_inode_revokes_writer(self):
        with self.boot() as b:
            b.initialize_fresh(confirmed=True)
            j = b.open_journal()
            b.lock_path.rename(b.lock_path.with_suffix(".original"))
            b.lock_path.touch(mode=0o600)
            current = j.state
            current["initialized"] = True
            with self.assertRaises(BootstrapError):
                j.persist_recognition(current, revision=j.revision)
            self.assertFalse(json.loads(self.path.read_text())["initialized"])

    def test_inherited_process_identity_cannot_write(self):
        with self.boot() as b:
            b.initialize_fresh(confirmed=True)
            j = b.open_journal()
            current = j.state
            current["initialized"] = True
            with patch("space_weather_monitor.runtime_bootstrap.os.getpid",
                       return_value=os.getpid() + 1):
                with self.assertRaises(BootstrapError):
                    j.persist_recognition(current, revision=j.revision)
            self.assertFalse(json.loads(self.path.read_text())["initialized"])

    def test_lock_survives_state_atomic_replacement(self):
        with self.boot() as b:
            b.initialize_fresh(confirmed=True)
            j = b.open_journal()
            current = j.state
            current["initialized"] = True
            self.assertTrue(j.persist_recognition(current, revision=j.revision).committed)
            with self.assertRaises(BootstrapError):
                with self.boot():
                    pass
        with self.boot() as b:
            self.assertTrue(b.open_journal().state["initialized"])

    def test_journal_cannot_write_after_lock_release(self):
        with self.boot() as b:
            b.initialize_fresh(confirmed=True)
            j = b.open_journal()
        state = j.state
        state["initialized"] = True
        with self.assertRaises(BootstrapError):
            j.persist_recognition(state, revision=j.revision)
        self.assertFalse(json.loads(self.path.read_text())["initialized"])


if __name__ == "__main__":
    unittest.main()
