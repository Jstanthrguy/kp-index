from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import space_weather_monitor.history as history_module
from space_weather_monitor.app import MonitorWindow
from space_weather_monitor.history import (
    AUTHORITY_REVISION,
    NEW_EFFECTIVE_OBSERVATION,
    KpHistoryJournal,
    SCHEMA_ID,
    SCHEMA_VERSION,
    history_path,
)
from space_weather_monitor.models import KpObservation, SpaceWeatherSnapshot


UTC = timezone.utc
NOW = datetime(2026, 8, 19, 18, 0, tzinfo=UTC)
CHECK = datetime(2026, 8, 19, 18, 1, tzinfo=UTC)


def snapshot(
    *,
    observation_time: datetime = NOW,
    fetched_at: datetime = NOW + timedelta(seconds=30),
    kp: float = 5.0,
    source_kind: str = "three_hour_current_estimated",
    source_label: str = "NOAA test source",
    source_url: str = "https://example.test/kp",
    period_hours: int | None = 3,
) -> SpaceWeatherSnapshot:
    return SpaceWeatherSnapshot(
        fetched_at_utc=fetched_at,
        kp=KpObservation(
            time_utc=observation_time,
            estimated_kp=kp,
            kp_code=f"{kp:.2f}",
            integer_kp=int(kp),
            source_kind=source_kind,
            source_label=source_label,
            source_url=source_url,
            period_hours=period_hours,
        ),
    )


def complete_json_records(path: Path) -> list[dict]:
    records: list[dict] = []

    if not path.exists():
        return records

    for line in path.read_bytes().splitlines():
        try:
            value = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            records.append(value)

    return records


def fake_window(*, history=...):
    view = SimpleNamespace(
        set_refresh_in_progress=Mock(),
    )

    window = SimpleNamespace(
        _closing=False,
        last_check_completed_at_utc=None,
        _poll_in_progress=True,
        _manual_refresh_in_progress=False,
        snapshot=None,
        engine=SimpleNamespace(update=Mock(return_value=[])),
        notifier=SimpleNamespace(deliver=Mock(return_value=[])),
        state={},
        landing_page_view=view,
        _retained_output_failures=(),
        _render=Mock(),
        _update_mute_button=Mock(),
    )

    if history is not ...:
        window.history = history

    return window


class HistoryJournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "space-weather-monitor" / "kp_history.jsonl"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def journal(self) -> KpHistoryJournal:
        return KpHistoryJournal(self.path)

    def test_canonical_path_uses_xdg_state_root(self) -> None:
        state_root = self.root / "xdg-state"

        with patch.dict(
            os.environ,
            {"XDG_STATE_HOME": str(state_root)},
            clear=False,
        ):
            self.assertEqual(
                state_root / "space-weather-monitor" / "kp_history.jsonl",
                history_path(),
            )

    def test_first_record_has_canonical_schema_and_utc_serialization(self) -> None:
        self.assertTrue(self.journal().append_snapshot(snapshot(), CHECK))

        records = complete_json_records(self.path)
        self.assertEqual(1, len(records))

        record = records[0]

        self.assertEqual(SCHEMA_ID, record["schema_id"])
        self.assertEqual(SCHEMA_VERSION, record["schema_version"])
        self.assertEqual(
            NEW_EFFECTIVE_OBSERVATION,
            record["record_disposition"],
        )
        self.assertEqual("2026-08-19T18:01:00+00:00", record["check_completed_at_utc"])
        self.assertEqual("2026-08-19T18:00:30+00:00", record["snapshot_fetched_at_utc"])
        self.assertEqual("2026-08-19T18:00:00+00:00", record["observation_time_utc"])
        self.assertEqual(3, record["period_hours"])
        self.assertEqual("2026-08-19T21:00:00+00:00", record["period_end_utc"])
        self.assertEqual(5.0, record["kp"])
        self.assertEqual(5, record["kp_class"])
        self.assertEqual(1, record["g_level"])
        self.assertEqual("G1 Minor", record["g_label"])
        self.assertEqual("three_hour_current_estimated", record["source_kind"])
        self.assertEqual("NOAA test source", record["source_label"])
        self.assertEqual("https://example.test/kp", record["source_url"])
        self.assertTrue(record["drives_threshold_alerts"])

    def test_exact_repeat_does_not_append(self) -> None:
        journal = self.journal()
        result = snapshot()

        self.assertTrue(journal.append_snapshot(result, CHECK))
        first_bytes = self.path.read_bytes()

        self.assertFalse(
            journal.append_snapshot(
                result,
                CHECK + timedelta(minutes=1),
            )
        )

        self.assertEqual(first_bytes, self.path.read_bytes())
        self.assertEqual(1, len(complete_json_records(self.path)))

    def test_new_effective_period_appends_new_observation(self) -> None:
        journal = self.journal()

        self.assertTrue(journal.append_snapshot(snapshot(), CHECK))
        self.assertTrue(
            journal.append_snapshot(
                snapshot(
                    observation_time=NOW + timedelta(hours=3),
                    fetched_at=NOW + timedelta(hours=3, seconds=30),
                    kp=4.0,
                ),
                CHECK + timedelta(hours=3),
            )
        )

        records = complete_json_records(self.path)
        self.assertEqual(2, len(records))
        self.assertEqual(
            NEW_EFFECTIVE_OBSERVATION,
            records[1]["record_disposition"],
        )

    def test_same_period_value_change_is_authority_revision(self) -> None:
        journal = self.journal()

        self.assertTrue(journal.append_snapshot(snapshot(kp=5.0), CHECK))
        self.assertTrue(
            journal.append_snapshot(
                snapshot(kp=5.33),
                CHECK + timedelta(minutes=1),
            )
        )

        records = complete_json_records(self.path)
        self.assertEqual(2, len(records))
        self.assertEqual(
            AUTHORITY_REVISION,
            records[1]["record_disposition"],
        )
        self.assertEqual(5.33, records[1]["kp"])

    def test_same_period_estimated_to_observed_is_authority_revision(self) -> None:
        journal = self.journal()

        self.assertTrue(
            journal.append_snapshot(
                snapshot(source_kind="three_hour_current_estimated"),
                CHECK,
            )
        )
        self.assertTrue(
            journal.append_snapshot(
                snapshot(source_kind="three_hour_current_observed"),
                CHECK + timedelta(minutes=1),
            )
        )

        records = complete_json_records(self.path)
        self.assertEqual(2, len(records))
        self.assertEqual(
            AUTHORITY_REVISION,
            records[1]["record_disposition"],
        )
        self.assertEqual(
            "three_hour_current_observed",
            records[1]["source_kind"],
        )

    def test_source_label_only_change_does_not_append(self) -> None:
        journal = self.journal()

        self.assertTrue(
            journal.append_snapshot(
                snapshot(source_label="first wording"),
                CHECK,
            )
        )
        self.assertFalse(
            journal.append_snapshot(
                snapshot(source_label="second wording"),
                CHECK + timedelta(minutes=1),
            )
        )

        self.assertEqual(1, len(complete_json_records(self.path)))

    def test_minute_only_record_is_provisional_and_non_alerting(self) -> None:
        journal = self.journal()

        self.assertTrue(
            journal.append_snapshot(
                snapshot(
                    observation_time=NOW + timedelta(minutes=1),
                    kp=4.67,
                    source_kind="minute_only",
                    source_label="NOAA developing one-minute estimate (provisional only)",
                    period_hours=None,
                ),
                CHECK,
            )
        )

        record = complete_json_records(self.path)[0]

        self.assertIsNone(record["period_hours"])
        self.assertIsNone(record["period_end_utc"])
        self.assertEqual("minute_only", record["source_kind"])
        self.assertFalse(record["drives_threshold_alerts"])
        self.assertEqual(5, record["kp_class"])

    def test_restart_does_not_duplicate_last_unchanged_state(self) -> None:
        result = snapshot()

        self.assertTrue(
            KpHistoryJournal(self.path).append_snapshot(result, CHECK)
        )

        self.assertFalse(
            KpHistoryJournal(self.path).append_snapshot(
                result,
                CHECK + timedelta(minutes=2),
            )
        )

        self.assertEqual(1, len(complete_json_records(self.path)))

    def test_persisted_tail_is_loaded_lazily_once_per_journal_instance(self) -> None:
        first = snapshot()

        self.assertTrue(
            KpHistoryJournal(self.path).append_snapshot(
                first,
                CHECK,
            )
        )

        restarted = KpHistoryJournal(self.path)

        with patch(
            "space_weather_monitor.history._last_complete_valid_record",
            wraps=history_module._last_complete_valid_record,
        ) as scan:
            self.assertEqual(0, scan.call_count)

            self.assertFalse(
                restarted.append_snapshot(
                    first,
                    CHECK + timedelta(minutes=1),
                )
            )

            second = snapshot(
                observation_time=NOW + timedelta(hours=3),
                fetched_at=NOW + timedelta(hours=3, seconds=30),
                kp=4.0,
            )

            self.assertTrue(
                restarted.append_snapshot(
                    second,
                    CHECK + timedelta(hours=3),
                )
            )

            self.assertFalse(
                restarted.append_snapshot(
                    second,
                    CHECK + timedelta(hours=3, minutes=1),
                )
            )

            self.assertEqual(1, scan.call_count)

        records = complete_json_records(self.path)
        self.assertEqual(2, len(records))
        self.assertEqual(5.0, records[0]["kp"])
        self.assertEqual(4.0, records[1]["kp"])

    def test_failed_append_does_not_advance_cached_authority_state(self) -> None:
        journal = self.journal()

        self.assertTrue(
            journal.append_snapshot(
                snapshot(kp=5.0),
                CHECK,
            )
        )

        revision = snapshot(kp=5.33)

        with patch.object(
            journal,
            "_append_record",
            side_effect=OSError("simulated append failure"),
        ):
            with self.assertRaisesRegex(OSError, "simulated append failure"):
                journal.append_snapshot(
                    revision,
                    CHECK + timedelta(minutes=1),
                )

        self.assertTrue(
            journal.append_snapshot(
                revision,
                CHECK + timedelta(minutes=2),
            )
        )

        records = complete_json_records(self.path)

        self.assertEqual(2, len(records))
        self.assertEqual(5.0, records[0]["kp"])
        self.assertEqual(5.33, records[1]["kp"])
        self.assertEqual(
            AUTHORITY_REVISION,
            records[1]["record_disposition"],
        )

    def test_write_then_raise_invalidates_cache_and_retry_deduplicates(self) -> None:
        journal = self.journal()

        self.assertTrue(
            journal.append_snapshot(
                snapshot(kp=5.0),
                CHECK,
            )
        )

        revision = snapshot(kp=5.33)
        original_append = journal._append_record

        def append_then_raise(record):
            original_append(record)
            raise OSError("simulated post-write failure")

        with patch.object(
            journal,
            "_append_record",
            side_effect=append_then_raise,
        ):
            with self.assertRaisesRegex(
                OSError,
                "simulated post-write failure",
            ):
                journal.append_snapshot(
                    revision,
                    CHECK + timedelta(minutes=1),
                )

        # The failed call actually persisted a complete revision before
        # reporting failure. The retry must rescan disk and suppress a
        # duplicate rather than trusting stale in-memory authority state.
        self.assertFalse(
            journal.append_snapshot(
                revision,
                CHECK + timedelta(minutes=2),
            )
        )

        records = complete_json_records(self.path)

        self.assertEqual(2, len(records))
        self.assertEqual(5.0, records[0]["kp"])
        self.assertEqual(5.33, records[1]["kp"])
        self.assertEqual(
            AUTHORITY_REVISION,
            records[1]["record_disposition"],
        )

    def test_incomplete_tail_is_ignored_and_next_record_starts_new_line(self) -> None:
        self.assertTrue(self.journal().append_snapshot(snapshot(), CHECK))

        with self.path.open("ab") as handle:
            handle.write(
                b'{"schema_id":"kp_index.kp_history_record",'
                b'"schema_version":1,"record_disposition":'
            )

        restarted = KpHistoryJournal(self.path)

        self.assertTrue(
            restarted.append_snapshot(
                snapshot(
                    observation_time=NOW + timedelta(hours=3),
                    fetched_at=NOW + timedelta(hours=3, seconds=30),
                    kp=6.0,
                ),
                CHECK + timedelta(hours=3),
            )
        )

        raw_lines = self.path.read_bytes().splitlines()
        parsed = complete_json_records(self.path)

        self.assertEqual(3, len(raw_lines))
        self.assertEqual(2, len(parsed))
        self.assertEqual(5.0, parsed[0]["kp"])
        self.assertEqual(6.0, parsed[1]["kp"])
        self.assertEqual(
            NEW_EFFECTIVE_OBSERVATION,
            parsed[1]["record_disposition"],
        )

    def test_snapshot_without_usable_kp_does_not_create_history(self) -> None:
        result = SpaceWeatherSnapshot(fetched_at_utc=NOW)

        self.assertFalse(
            self.journal().append_snapshot(
                result,
                CHECK,
            )
        )

        self.assertFalse(self.path.exists())


class ApplicationIntegrationTests(unittest.TestCase):
    def test_history_runs_after_existing_operational_side_effects_and_failure_is_contained(
        self,
    ) -> None:
        order: list[str] = []
        event = object()

        history = SimpleNamespace(
            append_snapshot=Mock()
        )

        def history_append(*_args):
            order.append("history")
            raise OSError("simulated journal failure")

        history.append_snapshot.side_effect = history_append

        window = fake_window(history=history)

        def engine_update(_snapshot):
            order.append("engine")
            return [event]

        def notifier_deliver(_event):
            order.append("notify")
            return []

        window.engine.update.side_effect = engine_update
        window.notifier.deliver.side_effect = notifier_deliver
        window._render.side_effect = lambda *_args: order.append("render")
        window._update_mute_button.side_effect = lambda: order.append("mute")

        result = snapshot()

        with (
            patch(
                "space_weather_monitor.app.utc_now",
                return_value=CHECK,
            ),
            patch(
                "space_weather_monitor.app.save_state",
                side_effect=lambda _state: order.append("state"),
            ) as save,
        ):
            continuation = MonitorWindow._apply_snapshot(window, result)

        self.assertFalse(continuation)
        self.assertEqual(
            ["engine", "notify", "state", "render", "mute", "history"],
            order,
        )
        save.assert_called_once_with(window.state)
        history.append_snapshot.assert_called_once_with(result, CHECK)
        window._render.assert_called_once()
        window._update_mute_button.assert_called_once_with()

    def test_legacy_fake_window_without_history_collaborator_performs_no_history_io(
        self,
    ) -> None:
        isolated_state = Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda: __import__("shutil").rmtree(
                isolated_state,
                ignore_errors=True,
            )
        )

        window = fake_window()
        result = snapshot()

        with (
            patch.dict(
                os.environ,
                {"XDG_STATE_HOME": str(isolated_state)},
                clear=False,
            ),
            patch(
                "space_weather_monitor.app.utc_now",
                return_value=CHECK,
            ),
            patch("space_weather_monitor.app.save_state"),
        ):
            continuation = MonitorWindow._apply_snapshot(window, result)
            candidate = history_path()

        self.assertFalse(continuation)
        self.assertFalse(candidate.exists())


if __name__ == "__main__":
    unittest.main()
