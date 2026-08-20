from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from space_weather_monitor.history_reader import (
    AUTHORITY_REVISION,
    NEW_EFFECTIVE_OBSERVATION,
    SCHEMA_ID,
    SCHEMA_VERSION,
    read_history,
)


def record(**changes):
    value = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "record_disposition": NEW_EFFECTIVE_OBSERVATION,
        "check_completed_at_utc": "2026-08-19T18:01:00+00:00",
        "snapshot_fetched_at_utc": "2026-08-19T18:00:30+00:00",
        "observation_time_utc": "2026-08-19T18:00:00+00:00",
        "period_hours": 3,
        "period_end_utc": "2026-08-19T21:00:00+00:00",
        "kp": 4.67,
        "kp_class": 5,
        "g_level": 0,
        "g_label": "Stored historical label",
        "source_kind": "three_hour_current_estimated",
        "source_label": "Synthetic persisted source",
        "source_url": "https://example.test/synthetic",
        "drives_threshold_alerts": True,
    }
    value.update(changes)
    return value


class HistoryReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "isolated" / "history.jsonl"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_lines(self, *values, final_newline: bool = True) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        encoded = b"\n".join(
            json.dumps(value, separators=(",", ":")).encode("utf-8")
            for value in values
        )
        if final_newline and values:
            encoded += b"\n"
        self.path.write_bytes(encoded)

    def test_valid_schema_v1_record_is_accepted(self) -> None:
        self.write_lines(record())

        result = read_history(self.path)

        self.assertEqual(1, len(result.records))
        accepted = result.records[0]
        self.assertEqual(SCHEMA_ID, accepted.schema_id)
        self.assertEqual(SCHEMA_VERSION, accepted.schema_version)
        self.assertEqual(4.67, accepted.kp)
        self.assertEqual(0, result.malformed_record_count)
        self.assertEqual(0, result.unsupported_record_count)

    def test_multiple_valid_records_preserve_journal_order(self) -> None:
        self.write_lines(
            record(kp=2.0, observation_time_utc="2026-08-19T12:00:00+00:00"),
            record(kp=6.0, observation_time_utc="2026-08-19T18:00:00+00:00"),
            record(kp=3.0, observation_time_utc="2026-08-19T15:00:00+00:00"),
        )

        result = read_history(self.path)

        self.assertEqual([2.0, 6.0, 3.0], [item.kp for item in result.records])

    def test_authority_revision_and_same_period_records_are_retained(self) -> None:
        effective_time = "2026-08-19T18:00:00+00:00"
        self.write_lines(
            record(kp=4.67, observation_time_utc=effective_time),
            record(
                record_disposition=AUTHORITY_REVISION,
                kp=5.0,
                observation_time_utc=effective_time,
                source_kind="three_hour_current_observed",
            ),
        )

        result = read_history(self.path)

        self.assertEqual(2, len(result.records))
        self.assertEqual(AUTHORITY_REVISION, result.records[1].record_disposition)
        self.assertEqual(
            result.records[0].observation_time_utc,
            result.records[1].observation_time_utc,
        )
        self.assertEqual([4.67, 5.0], [item.kp for item in result.records])

    def test_minute_only_nullable_fields_and_eligibility_are_preserved(self) -> None:
        self.write_lines(
            record(
                source_kind="minute_only",
                period_hours=None,
                period_end_utc=None,
                drives_threshold_alerts=False,
            )
        )

        accepted = read_history(self.path).records[0]

        self.assertEqual("minute_only", accepted.source_kind)
        self.assertIsNone(accepted.period_hours)
        self.assertIsNone(accepted.period_end_utc)
        self.assertFalse(accepted.drives_threshold_alerts)

    def test_stored_class_and_g_fields_are_not_recomputed_from_kp(self) -> None:
        self.write_lines(
            record(
                kp=0.0,
                kp_class=8,
                g_level=4,
                g_label="Persisted authority, deliberately unlike Kp",
            )
        )

        accepted = read_history(self.path).records[0]

        self.assertEqual(0.0, accepted.kp)
        self.assertEqual(8, accepted.kp_class)
        self.assertEqual(4, accepted.g_level)
        self.assertEqual(
            "Persisted authority, deliberately unlike Kp",
            accepted.g_label,
        )

    def test_missing_journal_is_empty_and_not_created(self) -> None:
        self.assertFalse(self.path.exists())

        result = read_history(self.path)

        self.assertEqual((), result.records)
        self.assertIsNone(result.read_error)
        self.assertFalse(self.path.exists())

    def test_empty_journal_is_normal_empty_result(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"")

        result = read_history(self.path)

        self.assertEqual((), result.records)
        self.assertEqual(0, result.malformed_record_count)
        self.assertEqual(0, result.incomplete_final_line_count)

    def test_incomplete_final_line_is_ignored_after_valid_record(self) -> None:
        self.path.parent.mkdir(parents=True)
        first = json.dumps(record()).encode("utf-8")
        self.path.write_bytes(first + b'\n{"schema_id":"kp_index')

        result = read_history(self.path)

        self.assertEqual(1, len(result.records))
        self.assertEqual(1, result.incomplete_final_line_count)
        self.assertEqual(0, result.malformed_record_count)

    def test_complete_json_without_final_newline_is_incomplete(self) -> None:
        self.write_lines(record(), final_newline=False)

        result = read_history(self.path)

        self.assertEqual((), result.records)
        self.assertEqual(1, result.incomplete_final_line_count)

    def test_malformed_interior_record_is_skipped_and_scan_continues(self) -> None:
        self.path.parent.mkdir(parents=True)
        first = json.dumps(record(kp=1.0)).encode("utf-8")
        later = json.dumps(record(kp=7.0)).encode("utf-8")
        self.path.write_bytes(first + b"\n{not-json}\n" + later + b"\n")

        result = read_history(self.path)

        self.assertEqual([1.0, 7.0], [item.kp for item in result.records])
        self.assertEqual(1, result.malformed_record_count)

    def test_unsupported_schema_id_is_skipped_nonfatally(self) -> None:
        self.write_lines(
            record(schema_id="another.history.schema", kp=1.0),
            record(kp=2.0),
        )

        result = read_history(self.path)

        self.assertEqual([2.0], [item.kp for item in result.records])
        self.assertEqual(1, result.unsupported_record_count)

    def test_unsupported_schema_version_is_skipped_nonfatally(self) -> None:
        self.write_lines(record(schema_version=2, kp=1.0), record(kp=2.0))

        result = read_history(self.path)

        self.assertEqual([2.0], [item.kp for item in result.records])
        self.assertEqual(1, result.unsupported_record_count)

    def test_malformed_and_unsupported_counts_are_separate(self) -> None:
        self.path.parent.mkdir(parents=True)
        unsupported = json.dumps(record(schema_version=99)).encode("utf-8")
        valid = json.dumps(record()).encode("utf-8")
        self.path.write_bytes(b"[]\n" + unsupported + b"\n{bad}\n" + valid + b"\n")

        result = read_history(self.path)

        self.assertEqual(1, len(result.records))
        self.assertEqual(2, result.malformed_record_count)
        self.assertEqual(1, result.unsupported_record_count)

    def test_non_utc_timestamp_is_malformed(self) -> None:
        self.write_lines(
            record(check_completed_at_utc="2026-08-19T11:01:00-07:00"),
            record(kp=2.0),
        )

        result = read_history(self.path)

        self.assertEqual([2.0], [item.kp for item in result.records])
        self.assertEqual(1, result.malformed_record_count)

    def test_unrepresentably_large_kp_is_malformed_and_scan_continues(self) -> None:
        self.write_lines(record(kp=10**1000), record(kp=2.0))

        result = read_history(self.path)

        self.assertEqual([2.0], [item.kp for item in result.records])
        self.assertEqual(1, result.malformed_record_count)

    def test_inconsistent_minute_only_record_is_malformed(self) -> None:
        self.write_lines(
            record(source_kind="minute_only", drives_threshold_alerts=True),
            record(kp=2.0),
        )

        result = read_history(self.path)

        self.assertEqual([2.0], [item.kp for item in result.records])
        self.assertEqual(1, result.malformed_record_count)

    def test_reading_never_changes_file_bytes(self) -> None:
        self.path.parent.mkdir(parents=True)
        before = (
            json.dumps(record()).encode("utf-8")
            + b"\n{malformed}\n"
            + json.dumps(record(schema_version=3)).encode("utf-8")
            + b"\n{incomplete"
        )
        self.path.write_bytes(before)

        result = read_history(self.path)

        self.assertEqual(1, len(result.records))
        self.assertEqual(before, self.path.read_bytes())

    def test_explicit_temporary_path_is_the_reported_path(self) -> None:
        self.write_lines(record())

        result = read_history(str(self.path))

        self.assertEqual(self.path, result.path)
        self.assertEqual(1, len(result.records))


if __name__ == "__main__":
    unittest.main()
