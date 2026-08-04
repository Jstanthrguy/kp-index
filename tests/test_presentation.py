from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from space_weather_monitor.config import DEFAULT_CONFIG
from space_weather_monitor.models import KpObservation, SpaceWeatherSnapshot
from space_weather_monitor.presentation import classify_data_health

UTC = timezone.utc
NOW = datetime(2026, 8, 2, 18, 8, tzinfo=UTC)


def authoritative_snapshot() -> SpaceWeatherSnapshot:
    return SpaceWeatherSnapshot(
        fetched_at_utc=NOW,
        kp=KpObservation(
            time_utc=datetime(2026, 8, 2, 18, 0, tzinfo=UTC),
            estimated_kp=5.0,
            kp_code="5.00",
            integer_kp=5,
            source_kind="three_hour_current_estimated",
            source_label="test",
            period_hours=3,
        ),
    )


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.config = deepcopy(DEFAULT_CONFIG)

    def classify(self, snapshot, *, now=NOW, completed=NOW, output_failures=()):
        return classify_data_health(
            snapshot,
            self.config,
            last_check_completed_at_utc=completed,
            now=now,
            output_failures=output_failures,
        )

    def test_current_status_is_stable_and_not_refresh_activity(self):
        health = self.classify(authoritative_snapshot())
        self.assertEqual(health.code, "CURRENT")
        self.assertIn("CURRENT", health.text)
        self.assertNotIn("Updating", health.text)

    def test_optional_source_failure_is_partial(self):
        snapshot = authoritative_snapshot()
        snapshot.errors["outlook"] = "simulated failure"
        health = self.classify(snapshot)
        self.assertEqual(health.code, "PARTIAL")
        self.assertIn("1 source unavailable", health.text)

    def test_minute_only_is_degraded(self):
        snapshot = authoritative_snapshot()
        snapshot.kp = KpObservation(
            time_utc=NOW,
            estimated_kp=3.0,
            kp_code="3",
            integer_kp=3,
            source_kind="minute_only",
            source_label="test provisional",
        )
        health = self.classify(snapshot)
        self.assertEqual(health.code, "DEGRADED")
        self.assertIn("provisional Kp only", health.text)

    def test_no_operational_kp_is_offline(self):
        snapshot = SpaceWeatherSnapshot(fetched_at_utc=NOW)
        snapshot.errors["kp"] = "no usable authority"
        health = self.classify(snapshot)
        self.assertEqual(health.code, "OFFLINE")

    def test_output_failure_is_degraded_without_overwriting_source_detail(self):
        snapshot = authoritative_snapshot()
        health = self.classify(snapshot, output_failures=["speech failed"])
        self.assertEqual(health.code, "DEGRADED")
        self.assertIn("speech failed", health.tooltip or "")

    def test_checked_age_uses_completion_not_acquisition_start(self):
        snapshot = authoritative_snapshot()
        snapshot.fetched_at_utc = NOW - timedelta(minutes=15)

        health = self.classify(
            snapshot,
            completed=NOW - timedelta(seconds=12),
        )

        self.assertIn("checked 12s ago", health.text)
        self.assertNotIn("15m", health.text)

    def test_checked_age_advances_across_formatter_boundaries(self):
        snapshot = authoritative_snapshot()
        for elapsed, expected in (
            (59, "59s"),
            (60, "1m"),
            (3600, "1h 0m"),
            (3660, "1h 1m"),
        ):
            with self.subTest(elapsed=elapsed):
                health = self.classify(
                    snapshot,
                    now=NOW + timedelta(seconds=elapsed),
                )
                self.assertIn(f"checked {expected} ago", health.text)

    def test_negative_checked_age_is_clamped_to_zero(self):
        health = self.classify(
            authoritative_snapshot(),
            completed=NOW + timedelta(seconds=30),
        )

        self.assertIn("checked 0s ago", health.text)
        self.assertNotIn("checked -", health.text)

    def test_completion_time_must_be_timezone_aware(self):
        with self.assertRaisesRegex(ValueError, "last_check_completed_at_utc"):
            self.classify(
                authoritative_snapshot(),
                completed=NOW.replace(tzinfo=None),
            )


if __name__ == "__main__":
    unittest.main()
