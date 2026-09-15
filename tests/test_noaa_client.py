from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from space_weather_monitor.config import DEFAULT_CONFIG
from space_weather_monitor.noaa_client import (
    ALERTS_URL,
    FORECAST_URL,
    GEOMAG_OUTLOOK_URL,
    KP_FALLBACK_URL,
    KP_URL,
    NoaaClient,
    NoaaDataError,
    active_warning_max,
    authoritative_hold,
    forecast_max,
    observed_max,
    select_operational_kp,
)
from space_weather_monitor.presentation import classify_data_health

FIXTURES = Path(__file__).parent / "fixtures"
UTC = timezone.utc
NOW = datetime(2026, 8, 2, 18, 8, tzinfo=UTC)


class FixtureClient(NoaaClient):
    def __init__(self, fixture: str):
        super().__init__()
        self.fixture = fixture

    def _fetch_json(self, _url: str, max_bytes: int = 2_000_000):
        del max_bytes
        return json.loads((FIXTURES / self.fixture).read_text(encoding="utf-8"))


class TextFixtureClient(NoaaClient):
    def __init__(self, fixture: str):
        super().__init__()
        self.fixture = fixture

    def _fetch_text(self, _url: str, max_bytes: int = 500_000):
        del max_bytes
        return (FIXTURES / self.fixture).read_text(encoding="utf-8")


class SnapshotFixtureClient(NoaaClient):
    def _fetch_json(self, url: str, max_bytes: int = 2_000_000):
        del max_bytes
        fixture_by_url = {
            KP_URL: "kp_reset.json",
            KP_FALLBACK_URL: "kp_three_hour.json",
            FORECAST_URL: "forecast_objects.json",
            ALERTS_URL: "alerts_warning.json",
        }
        fixture = fixture_by_url.get(url)
        if fixture is None:
            raise AssertionError(f"Unexpected URL: {url}")
        return json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))

    def _fetch_text(self, url: str, max_bytes: int = 500_000):
        del max_bytes
        if url != GEOMAG_OUTLOOK_URL:
            raise AssertionError(f"Unexpected text URL: {url}")
        return (FIXTURES / "geomag_outlook.txt").read_text(encoding="utf-8")


class MinuteOnlyFixtureClient(SnapshotFixtureClient):
    def fetch_observed_kp(self):
        raise NoaaDataError("simulated observed-feed failure")

    def fetch_forecast(self):
        raise NoaaDataError("simulated forecast failure")


class ForecastFailureFixtureClient(SnapshotFixtureClient):
    def fetch_forecast(self):
        raise NoaaDataError("simulated forecast failure")


class NoCurrentForecastFixtureClient(SnapshotFixtureClient):
    def fetch_forecast(self):
        points = super().fetch_forecast()
        return [
            point
            for point in points
            if not (
                point.time_utc <= NOW < point.period_end_utc
                and point.kind in {"estimated", "observed"}
            )
        ]


class NoaaClientTests(unittest.TestCase):
    def test_latest_minute_kp_record(self):
        observation = FixtureClient("kp.json").fetch_minute_kp()
        self.assertEqual(observation.estimated_kp, 5.0)
        self.assertEqual(observation.kp_code, "5Z")
        self.assertEqual(observation.source_kind, "minute_estimate")

    def test_latest_three_hour_observed_record(self):
        observation = FixtureClient("kp_three_hour.json").fetch_observed_kp()
        self.assertEqual(observation.estimated_kp, 5.67)
        self.assertEqual(observation.source_kind, "three_hour_observed")
        self.assertEqual(observation.period_hours, 3)

    def test_forecast_matrix(self):
        points = FixtureClient("forecast.json").fetch_forecast()
        self.assertEqual(len(points), 3)
        self.assertEqual(points[-1].kind, "predicted")
        self.assertEqual(points[-1].kp, 6.0)

    def test_forecast_object_records_current_noaa_shape(self):
        points = FixtureClient("forecast_objects.json").fetch_forecast()
        self.assertEqual(len(points), 4)
        self.assertEqual(points[0].kind, "observed")
        self.assertEqual(points[0].noaa_scale, "G2")
        self.assertEqual(points[1].kp, 5.0)
        self.assertEqual(points[-1].kind, "predicted")

    def test_current_three_hour_estimate_outranks_minute_reset(self):
        minute = FixtureClient("kp_reset.json").fetch_minute_kp()
        observed = FixtureClient("kp_three_hour.json").fetch_observed_kp()
        forecast = FixtureClient("forecast_objects.json").fetch_forecast()
        selected = select_operational_kp(minute, observed, forecast, now=NOW)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.estimated_kp, 5.0)
        self.assertEqual(selected.source_kind, "three_hour_current_estimated")
        self.assertTrue(selected.drives_threshold_alerts)

    def test_latest_observed_is_retained_without_current_estimate(self):
        minute = FixtureClient("kp_reset.json").fetch_minute_kp()
        observed = FixtureClient("kp_three_hour.json").fetch_observed_kp()
        selected = select_operational_kp(minute, observed, [], now=NOW)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.estimated_kp, 5.67)
        self.assertEqual(selected.source_kind, "three_hour_observed")

    def test_forecast_failure_falls_back_to_observed_and_marks_partial(self):
        with patch("space_weather_monitor.noaa_client.utc_now", return_value=NOW):
            snapshot = ForecastFailureFixtureClient().fetch_snapshot()

        self.assertIsNotNone(snapshot.kp)
        self.assertEqual(snapshot.kp.estimated_kp, 5.67)
        self.assertEqual(snapshot.kp.source_kind, "three_hour_observed")
        self.assertIn("forecast", snapshot.errors)

        health = classify_data_health(
            snapshot,
            DEFAULT_CONFIG,
            last_check_completed_at_utc=NOW,
            now=NOW,
        )
        self.assertEqual(health.code, "PARTIAL")

    def test_valid_forecast_without_current_point_falls_back_cleanly(self):
        with patch("space_weather_monitor.noaa_client.utc_now", return_value=NOW):
            snapshot = NoCurrentForecastFixtureClient().fetch_snapshot()

        self.assertTrue(snapshot.forecast)
        self.assertIsNotNone(snapshot.kp)
        self.assertEqual(snapshot.kp.estimated_kp, 5.67)
        self.assertEqual(snapshot.kp.source_kind, "three_hour_observed")
        self.assertNotIn("forecast", snapshot.errors)

        health = classify_data_health(
            snapshot,
            DEFAULT_CONFIG,
            last_check_completed_at_utc=NOW,
            now=NOW,
        )
        self.assertEqual(health.code, "CURRENT")

    def test_minute_only_is_explicit_and_non_alerting(self):
        minute = FixtureClient("kp_reset.json").fetch_minute_kp()
        selected = select_operational_kp(minute, None, [], now=NOW)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.source_kind, "minute_only")
        self.assertFalse(selected.drives_threshold_alerts)

    def test_snapshot_preserves_all_authorities(self):
        with patch("space_weather_monitor.noaa_client.utc_now", return_value=NOW):
            snapshot = SnapshotFixtureClient().fetch_snapshot()
        self.assertEqual(snapshot.minute_kp.estimated_kp, 0.0)
        self.assertEqual(snapshot.observed_kp.estimated_kp, 5.67)
        self.assertEqual(snapshot.kp.estimated_kp, 5.0)
        self.assertEqual(snapshot.kp.source_kind, "three_hour_current_estimated")
        self.assertEqual(snapshot.hold_kp_class, 6)
        self.assertIn("active NOAA Kp 6 warning", snapshot.hold_reason or "")
        self.assertIsNotNone(snapshot.outlook)
        self.assertEqual(snapshot.errors, {})

    def test_snapshot_minute_only_warns_and_does_not_fail(self):
        with patch("space_weather_monitor.noaa_client.utc_now", return_value=NOW):
            snapshot = MinuteOnlyFixtureClient().fetch_snapshot()
        self.assertEqual(snapshot.kp.source_kind, "minute_only")
        self.assertIn("kp", snapshot.warnings)
        self.assertIn("observed_kp", snapshot.errors)
        self.assertIn("forecast", snapshot.errors)


    def test_completed_observation_holds_storm_state_through_next_interval(self):
        observed = FixtureClient("kp_three_hour.json").fetch_observed_kp()
        hold, reason = authoritative_hold(observed, [], now=NOW)
        self.assertEqual(hold, 6)
        self.assertIn("latest completed observation", reason or "")

    def test_completed_observation_hold_expires_after_next_interval(self):
        observed = FixtureClient("kp_three_hour.json").fetch_observed_kp()
        later = datetime(2026, 8, 2, 21, 1, tzinfo=UTC)
        hold, reason = authoritative_hold(observed, [], now=later)
        self.assertIsNone(hold)
        self.assertIsNone(reason)

    def test_warning_validity_and_threshold_are_parsed(self):
        alerts = FixtureClient("alerts_warning.json").fetch_alerts()
        warning = active_warning_max(alerts, now=NOW)
        self.assertIsNotNone(warning)
        self.assertEqual(warning.threshold_kp, 6)
        self.assertEqual(warning.noaa_scale, "G2 - Moderate")
        self.assertEqual(warning.valid_to_utc, datetime(2026, 8, 2, 23, 59, tzinfo=UTC))

    def test_forecast_max_selects_future_estimated_or_predicted(self):
        points = FixtureClient("forecast_objects.json").fetch_forecast()
        maximum = forecast_max(points, now=datetime(2026, 8, 2, 17, 53, tzinfo=UTC))
        self.assertIsNotNone(maximum)
        self.assertEqual(maximum.kp, 6.0)

    def test_three_day_geomagnetic_outlook_and_cumulative_thresholds(self):
        outlook = TextFixtureClient("geomag_outlook.txt").fetch_outlook()
        self.assertEqual(len(outlook.days), 3)
        self.assertEqual(outlook.days[0].date_utc.isoformat(), "2026-08-02")
        self.assertEqual(
            outlook.days[0].cumulative_threshold_probabilities,
            {4: 90, 5: 75, 6: 50, 7: 10},
        )

    def test_observed_max_uses_highest_observed_point_in_window(self):
        points = FixtureClient("forecast_objects.json").fetch_forecast()
        peak = observed_max(points, now=NOW)
        self.assertIsNotNone(peak)
        self.assertEqual(peak.kp, 5.67)

    def test_filters_non_geomagnetic_alerts(self):
        alerts = FixtureClient("alerts.json").fetch_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].product_id, "K05A")
        self.assertEqual(alerts[0].headline, "ALERT: Geomagnetic K-index of 5")


if __name__ == "__main__":
    unittest.main()
