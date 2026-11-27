from dataclasses import FrozenInstanceError, replace
import json
import os
from pathlib import Path
import stat
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from space_weather_monitor.config import default_state
from space_weather_monitor.notification_async_transport import (
    NotificationRequest, Operation, TransactionId,
)
from space_weather_monitor.notification_persistence import (
    EXPOSURE_KEY, DurableStateStore, ExposureJournal, ExposureRecord, LoadStatus,
    PersistenceError, Phase, PublicationDisposition as Disposition,
    PublicationPermit, SaveStatus,
)


def state_for(episode=1, *, active=True):
    state = default_state()
    state["initialized"] = bool(episode)
    state["channels"]["notification"].update(episode=episode, active=active)
    state[EXPOSURE_KEY] = None
    return state


def request(seq=1, *, episode=1, session="local", replacement=False):
    return NotificationRequest(
        TransactionId(session, seq), Operation.PUBLISH, "production",
        "kp_notification", 0.0, 0, 0, title="Kp", kp_class=5,
        episode=episode, notification_id=19 if replacement else 0,
        expected_owner=":1.42" if replacement else None,
        owner_epoch=1 if replacement else None,
        slot_generation=1 if replacement else None,
    )


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "state.json"
        self.store = DurableStateStore(self.path)
        self.assertTrue(self.store.commit(state_for()).committed)
        self.journal = ExposureJournal(self.store, "local")

    def restart(self):
        return ExposureJournal(DurableStateStore(self.path), "restarted")

    def prepare(self, req=None):
        req = req or request()
        permit = self.journal.prepare(req)
        self.assertIsNotNone(permit)
        return permit

    def live(self):
        permit = self.prepare()
        self.assertTrue(self.journal.take(permit, permit.request))
        self.assertTrue(self.journal.finish(permit, Disposition.LIVE).committed)
        return permit

    def advance_episode(self):
        state = self.journal.state
        state["channels"]["notification"].update(
            episode=2, active=True, highest_notified_class=None,
            last_escalation_attempt_class=None, acknowledged=False,
            delivery_uncertain_episode=None,
        )
        return self.journal.persist_recognition(state, revision=self.journal.revision)

    def test_immutable_record_roundtrip(self):
        for phase in Phase:
            item = ExposureRecord(1, phase)
            self.assertEqual(ExposureRecord.from_json(item.to_json()), item)
            with self.assertRaises(FrozenInstanceError):
                item.episode = 2

    def test_invalid_records_rejected(self):
        valid = ExposureRecord(1, Phase.PENDING).to_json()
        for raw in ([], {}, dict(valid, episode=True), dict(valid, episode=0),
                    dict(valid, phase="bogus"), dict(valid, version=True),
                    dict(valid, version=2), dict(valid, notification_id=19)):
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                ExposureRecord.from_json(raw)

    def test_legacy_preserved_without_grant(self):
        state = state_for()
        state.pop(EXPOSURE_KEY)
        state["channels"]["notification"].update(acknowledged=True, highest_notified_class=6)
        self.path.write_text(json.dumps(state))
        loaded = self.restart()
        self.assertIs(loaded.load_status, LoadStatus.LEGACY)
        self.assertEqual(loaded.state, state)
        self.assertIsNone(loaded.prepare(request(session="restarted")))
        with self.assertRaises(PersistenceError):
            loaded.initialize_new(default_state())
        self.assertEqual(json.loads(self.path.read_text()), state)

    def test_pre_i2_legacy_is_not_clean(self):
        state = default_state()
        for key in ("episode", "highest_notified_class", "last_escalation_attempt_class",
                    "acknowledged", "delivery_uncertain_episode"):
            del state["channels"]["notification"][key]
        self.path.write_text(json.dumps(state))
        self.assertIs(self.restart().load_status, LoadStatus.LEGACY)

    def test_missing_requires_explicit_fresh_decision(self):
        self.path.unlink()
        loaded = self.restart()
        self.assertIs(loaded.load_status, LoadStatus.MISSING)
        self.assertIsNone(loaded.prepare(request(session="restarted")))
        with self.assertRaises(PersistenceError):
            loaded.initialize_new(state_for())
        self.assertFalse(self.path.exists())
        self.assertTrue(loaded.initialize_new(default_state()).committed)
        self.assertIsNone(loaded.exposure)
        self.assertIsNone(loaded.prepare(request(session="restarted")))

    def test_corrupt_json_not_overwritten(self):
        for raw in ("{", "[]", '{"channels":{},"channels":{}}', '{"x":NaN}'):
            with self.subTest(raw=raw):
                self.path.write_text(raw)
                loaded = self.restart()
                self.assertIs(loaded.load_status, LoadStatus.INVALID)
                self.assertIsNone(loaded.prepare(request(session="restarted")))
                with self.assertRaises(PersistenceError):
                    loaded.initialize_new(default_state())
                self.assertEqual(self.path.read_text(), raw)

    def test_malformed_exposure_load_fails_closed(self):
        for raw in (False, {"version": 2, "episode": 1, "phase": "live_exposure"},
                    ExposureRecord(2, Phase.LIVE).to_json()):
            with self.subTest(raw=raw):
                state = state_for()
                state[EXPOSURE_KEY] = raw
                self.path.write_text(json.dumps(state))
                self.assertIs(self.restart().load_status, LoadStatus.INVALID)

    def test_unreadable_not_missing(self):
        with patch.object(Path, "open", side_effect=PermissionError("denied")):
            self.assertIs(self.store.load().status, LoadStatus.IO_ERROR)

    def test_state_snapshot_detached(self):
        state = self.journal.state
        state["channels"]["notification"]["active"] = False
        self.assertTrue(self.journal.state["channels"]["notification"]["active"])
        self.assertTrue(self.prepare())

    def test_recognition_cannot_change_exposure(self):
        self.live()
        state = self.journal.state
        state[EXPOSURE_KEY] = None
        with self.assertRaises(PersistenceError):
            self.journal.persist_recognition(state, revision=self.journal.revision)

    def test_stale_recognition_snapshot_rejected(self):
        state, revision = self.journal.state, self.journal.revision
        self.assertTrue(self.journal.persist_recognition(state, revision=revision).committed)
        with self.assertRaises(PersistenceError):
            self.journal.persist_recognition(state, revision=revision)

    def test_recognition_cannot_forge_ack(self):
        state = self.journal.state
        state["channels"]["notification"]["acknowledged"] = True
        with self.assertRaises(PersistenceError):
            self.journal.persist_recognition(state, revision=self.journal.revision)

    def test_failed_recognition_blocks_prepare_retry_does_not_issue(self):
        state = self.journal.state
        state["last_kp"] = 5
        with patch("os.fsync", side_effect=OSError("disk")):
            self.assertIs(self.journal.persist_recognition(
                state, revision=self.journal.revision).status, SaveStatus.FAILED)
        self.assertTrue(self.journal.dirty)
        self.assertIsNone(self.journal.prepare(request()))
        self.assertTrue(self.journal.retry().committed)
        self.assertEqual(self.store.load().state["last_kp"], 5)
        self.assertIsNone(self.journal.exposure)

    def test_pending_persisted_before_permit_and_no_transient_ids(self):
        permit = self.prepare()
        raw = self.store.load().state[EXPOSURE_KEY]
        self.assertEqual(raw, ExposureRecord(1, Phase.PENDING).to_json())
        self.assertEqual(set(raw), {"version", "episode", "phase"})
        self.assertTrue(self.journal.take(permit, permit.request))
        self.assertFalse(self.journal.take(permit, permit.request))

    def test_untrusted_or_duplicate_permit_rejected(self):
        permit = self.prepare()
        self.assertFalse(self.journal.take(PublicationPermit(permit.request), permit.request))
        self.assertFalse(self.journal.take(permit, replace(permit.request)))
        with self.assertRaises(PersistenceError):
            self.journal.finish(permit, Disposition.LIVE)
        self.assertTrue(self.journal.finish(permit, Disposition.NOT_SENT).committed)
        self.assertIsNone(self.journal.prepare(permit.request))

    def test_pending_survives_restart_before_and_after_take(self):
        permit = self.prepare()
        for taken in (False, True):
            if taken:
                self.assertTrue(self.journal.take(permit, permit.request))
            new = self.restart()
            self.assertEqual(new.exposure, ExposureRecord(1, Phase.UNRESOLVED))
            self.assertIsNone(new.prepare(request(session="restarted")))
            self.assertFalse(new.take(permit, permit.request))
            if taken:
                self.assertTrue(new.retry().committed)
                self.assertIsNone(new.prepare(request(session="restarted")))

    def test_live_survives_restart(self):
        permit = self.live()
        new = self.restart()
        self.assertEqual(new.exposure, ExposureRecord(1, Phase.UNRESOLVED))
        with self.assertRaises(PersistenceError):
            new.retire(permit)
        self.assertIsNone(new.prepare(request(session="restarted")))

    def test_no_send_restores_empty(self):
        permit = self.prepare()
        self.assertTrue(self.journal.finish(permit, Disposition.NOT_SENT).committed)
        self.assertIsNone(self.restart().exposure)
        self.assertIsNotNone(self.journal.prepare(request(2)))

    def test_no_send_replacement_restores_prior_live(self):
        first = self.live()
        second = self.prepare(request(2, replacement=True))
        self.assertTrue(self.journal.take(second, second.request))
        self.assertTrue(self.journal.finish(second, Disposition.NOT_SENT).committed)
        self.assertEqual(self.journal.exposure, ExposureRecord(1, Phase.LIVE))
        self.assertTrue(self.journal.retire(first).committed)
        self.assertIsNone(self.restart().exposure)

    def test_successful_replacement_keeps_fence(self):
        first = self.live()
        second = self.prepare(request(2, replacement=True))
        self.assertTrue(self.journal.take(second, second.request))
        self.assertTrue(self.journal.finish(second, Disposition.LIVE).committed)
        with self.assertRaises(PersistenceError):
            self.journal.retire(first)
        self.assertIsNone(self.journal.prepare(request(3)))
        self.assertEqual(self.restart().exposure, ExposureRecord(1, Phase.UNRESOLVED))

    def test_uncertain_replacement_cannot_authorize_another(self):
        self.live()
        second = self.prepare(request(2, replacement=True))
        self.assertTrue(self.journal.take(second, second.request))
        self.assertTrue(self.journal.finish(second, Disposition.UNRESOLVED).committed)
        self.assertIsNone(self.journal.prepare(request(3, replacement=True)))
        self.assertIsNone(self.journal.prepare(request(4)))
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)

    def test_qualified_retirement_releases_fence(self):
        permit = self.live()
        self.assertTrue(self.journal.retire(permit).committed)
        self.assertIsNone(self.restart().exposure)
        with self.assertRaises(PersistenceError):
            self.journal.retire(permit)

    def test_early_retirement_does_not_leave_live_exposure(self):
        permit = self.prepare()
        self.assertTrue(self.journal.take(permit, permit.request))
        self.assertTrue(self.journal.finish(permit, Disposition.RETIRED).committed)
        self.assertIsNone(self.restart().exposure)
        with self.assertRaises(PersistenceError):
            self.journal.retire(permit)

    def test_rearm_does_not_erase_exposure(self):
        permit = self.live()
        self.assertTrue(self.advance_episode().committed)
        self.assertEqual(self.journal.exposure.episode, 1)
        self.assertIsNone(self.journal.prepare(request(2, episode=2)))
        self.assertTrue(self.journal.retire(permit).committed)
        self.assertIsNotNone(self.journal.prepare(request(2, episode=2)))

    def test_rearm_before_take_revokes_send(self):
        permit = self.prepare()
        self.assertTrue(self.advance_episode().committed)
        self.assertFalse(self.journal.take(permit, permit.request))
        self.assertTrue(self.journal.finish(permit, Disposition.NOT_SENT).committed)
        self.assertIsNone(self.journal.exposure)

    def test_rearm_after_take_fences_late_success(self):
        permit = self.prepare()
        self.assertTrue(self.journal.take(permit, permit.request))
        self.assertTrue(self.advance_episode().committed)
        self.assertTrue(self.journal.finish(permit, Disposition.LIVE).committed)
        self.assertEqual(self.journal.exposure, ExposureRecord(1, Phase.UNRESOLVED))
        self.assertIsNone(self.journal.prepare(request(2, episode=2)))

    def test_foreign_manual_official_and_suppressed_not_admitted(self):
        for req in (request(session="other"), replace(request(), origin="manual"),
                    replace(request(), official_key="a"), replace(request(), suppression="muted"),
                    request(episode=2), request(replacement=True)):
            self.assertIsNone(self.journal.prepare(req))

    def test_existing_episode_uncertainty_not_erased(self):
        state = state_for()
        state["channels"]["notification"]["delivery_uncertain_episode"] = 1
        self.assertTrue(self.store.commit(state).committed)
        self.journal = ExposureJournal(self.store, "local")
        self.assertIsNone(self.journal.prepare(request()))

    def test_file_fsync_failure_denies_permit(self):
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.assertIsNone(self.journal.prepare(request()))
        self.assertIs(self.journal.last_save.status, SaveStatus.FAILED)
        self.assertTrue(self.journal.dirty)
        self.assertIsNone(self.store.load().state[EXPOSURE_KEY])
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertTrue(self.journal.retry().committed)
        self.assertIsNone(self.journal.prepare(request()))

    def test_directory_fsync_failure_denies_permit_even_after_replace(self):
        with patch("space_weather_monitor.notification_persistence._sync_directory",
                   side_effect=OSError("directory sync")):
            self.assertIsNone(self.journal.prepare(request()))
        self.assertIs(self.journal.last_save.status, SaveStatus.UNCERTAIN)
        self.assertEqual(self.restart().exposure, ExposureRecord(1, Phase.UNRESOLVED))
        self.assertTrue(self.journal.retry().committed)
        self.assertIsNone(self.restart().exposure)
        self.assertIsNone(self.journal.prepare(request()))

    def test_failed_replacement_preparation_restores_prior_fence(self):
        first = self.live()
        with patch("space_weather_monitor.notification_persistence._sync_directory",
                   side_effect=OSError("directory sync")):
            self.assertIsNone(self.journal.prepare(request(2, replacement=True)))
        self.assertEqual(self.journal.exposure, ExposureRecord(1, Phase.LIVE))
        self.assertTrue(self.journal.retry().committed)
        self.assertTrue(self.journal.retire(first).committed)

    def test_failed_live_result_retains_durable_pending(self):
        permit = self.prepare()
        self.assertTrue(self.journal.take(permit, permit.request))
        with patch("os.fsync", side_effect=OSError("file sync")):
            result = self.journal.finish(permit, Disposition.LIVE)
        self.assertIs(result.status, SaveStatus.FAILED)
        self.assertEqual(self.restart().exposure, ExposureRecord(1, Phase.UNRESOLVED))
        self.assertIsNone(self.journal.prepare(request(2, replacement=True)))
        self.assertTrue(self.journal.retry().committed)
        self.assertEqual(self.store.load().state[EXPOSURE_KEY]["phase"], Phase.LIVE.value)
        self.assertFalse(self.journal.take(permit, permit.request))

    def test_failed_retirement_preserves_prior_disk_fence(self):
        permit = self.live()
        with patch("os.fsync", side_effect=OSError("file sync")):
            self.assertIs(self.journal.retire(permit).status, SaveStatus.FAILED)
        self.assertIsNone(self.journal.prepare(request(2)))
        self.assertEqual(self.restart().exposure, ExposureRecord(1, Phase.UNRESOLVED))
        self.assertTrue(self.journal.retry().committed)
        self.assertIsNone(self.restart().exposure)

    def test_replace_failure_and_owned_cleanup(self):
        foreign = self.root / ".state.json.foreign"
        foreign.write_text("preserve")
        before = self.path.read_bytes()
        with patch("os.replace", side_effect=OSError("replace")):
            self.assertIsNone(self.journal.prepare(request()))
        self.assertIs(self.journal.last_save.status, SaveStatus.UNCERTAIN)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(foreign.read_text(), "preserve")
        self.assertEqual(set(self.root.iterdir()), {self.path, foreign})

    def test_exclusive_temp_creation_and_file_mode(self):
        with patch("tempfile.mkstemp", wraps=tempfile.mkstemp) as make:
            self.prepare()
        self.assertEqual(make.call_count, 1)
        self.assertEqual(make.call_args.kwargs["dir"], self.root)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_temp_creation_failure(self):
        with patch("tempfile.mkstemp", side_effect=PermissionError("write denied")):
            self.assertIsNone(self.journal.prepare(request()))
        self.assertIs(self.journal.last_save.status, SaveStatus.FAILED)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_serialization_failure_does_not_replace(self):
        state = state_for()
        state["bad"] = float("nan")
        before = self.path.read_bytes()
        self.assertIs(self.store.commit(state).status, SaveStatus.FAILED)
        self.assertEqual(self.path.read_bytes(), before)

    def test_new_parent_directories_resynced_after_failure(self):
        path = self.root / "first" / "second" / "state.json"
        store = DurableStateStore(path, anchor=self.root)
        with patch("space_weather_monitor.notification_persistence._sync_directory",
                   side_effect=OSError("parent sync")):
            self.assertIs(store.commit(state_for()).status, SaveStatus.FAILED)
        self.assertTrue((self.root / "first").is_dir())
        self.assertFalse(path.exists())
        from space_weather_monitor.notification_persistence import _sync_directory
        with patch("space_weather_monitor.notification_persistence._sync_directory",
                   wraps=_sync_directory) as sync:
            self.assertTrue(store.commit(state_for()).committed)
        self.assertEqual([c.args[0] for c in sync.call_args_list],
                         [self.root, self.root / "first", path.parent])

    def test_nonfinite_json_exponent_rejected(self):
        raw = json.dumps(state_for())[:-1] + ', "bad": 1e999}'
        self.path.write_text(raw)
        self.assertIs(self.restart().load_status, LoadStatus.INVALID)

    def test_nonstring_json_keys_rejected(self):
        state = state_for()
        state["bad"] = {1: "not a JSON object key"}
        self.assertIs(self.store.commit(state).status, SaveStatus.FAILED)

    def test_changed_symlink_path_is_not_missing(self):
        self.path.unlink()
        self.path.symlink_to(self.root / "missing.json")
        self.assertIs(self.store.load().status, LoadStatus.INVALID)

    def test_idle_continuity_loss_does_not_release_exposure(self):
        first = self.live()
        self.assertTrue(self.journal.mark_unresolved(first).committed)
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.journal.prepare(request(2, replacement=True)))
        self.assertIsNone(self.restart().prepare(request(session="restarted")))
        self.assertTrue(self.journal.retire(first).committed)

    def test_new_episode_cannot_forge_result_authority(self):
        state = self.journal.state
        state["channels"]["notification"].update(episode=2, acknowledged=True)
        with self.assertRaises(PersistenceError):
            self.journal.persist_recognition(state, revision=self.journal.revision)

    def test_qualified_state_missing_i2_field_fails_closed(self):
        for key in ("episode", "highest_notified_class", "last_escalation_attempt_class",
                    "acknowledged", "delivery_uncertain_episode"):
            with self.subTest(key=key):
                state = state_for()
                del state["channels"]["notification"][key]
                self.path.write_text(json.dumps(state))
                self.assertIs(self.restart().load_status, LoadStatus.INVALID)

    def test_invalid_episode_and_ack_consistency(self):
        for fields in ({"episode": 0}, {"acknowledged": True}):
            state = state_for()
            state["channels"]["notification"].update(fields)
            self.assertIs(self.store.commit(state).status, SaveStatus.FAILED)

    def test_fresh_initialization_cannot_discard_exposure(self):
        self.path.unlink()
        new = self.restart()
        state = default_state()
        state[EXPOSURE_KEY] = ExposureRecord(1, Phase.LIVE).to_json()
        with self.assertRaises(PersistenceError):
            new.initialize_new(state)
        self.assertFalse(self.path.exists())

    def test_partial_write_failure_removes_only_owned_temporary(self):
        before = self.path.read_bytes()
        real_fdopen = os.fdopen

        class PartialWriter:
            def __init__(self, fd, *args, **kwargs):
                self.stream = real_fdopen(fd, *args, **kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def write(self, data):
                self.stream.write(data[:15])
                raise OSError("injected partial write")

        with patch("os.fdopen", side_effect=PartialWriter):
            self.assertIsNone(self.journal.prepare(request()))
        self.assertIs(self.journal.last_save.status, SaveStatus.FAILED)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_file_sync_replace_directory_sync_order(self):
        events = []
        real_sync, real_replace = os.fsync, os.replace

        def sync(fd):
            events.append("dir_sync" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file_sync")
            return real_sync(fd)

        def rename(src, dst):
            events.append("replace")
            return real_replace(src, dst)

        with patch("os.fsync", side_effect=sync), patch("os.replace", side_effect=rename):
            self.prepare()
        self.assertEqual(events, ["file_sync", "replace", "dir_sync"])

    def test_write_failure_closes_temp_and_preserves_state(self):
        before = self.path.read_bytes()
        with patch("os.fdopen", side_effect=OSError("open stream failed")):
            self.assertIsNone(self.journal.prepare(request()))
        self.assertIs(self.journal.last_save.status, SaveStatus.FAILED)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_cross_thread_access_rejected(self):
        errors = []
        def worker():
            for operation in (lambda: self.journal.prepare(request()), self.store.load,
                              lambda: self.store.commit(state_for())):
                try:
                    operation()
                except RuntimeError as exc:
                    errors.append(str(exc))
        thread = Thread(target=worker)
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 3)
        self.assertIsNone(self.journal.exposure)


if __name__ == "__main__":
    unittest.main()
