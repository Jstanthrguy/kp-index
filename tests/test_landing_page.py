from __future__ import annotations

import ast
import inspect
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, is_dataclass
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import space_weather_monitor.landing_page as landing_page
from space_weather_monitor.config import DEFAULT_CONFIG
from space_weather_monitor.landing_page import build_landing_page_state
from space_weather_monitor.models import (
    ForecastPoint,
    GeomagneticOutlook,
    GeomagneticOutlookDay,
    KpObservation,
    OfficialAlert,
    SpaceWeatherSnapshot,
)
from space_weather_monitor.util import kp_color_hex


UTC = timezone.utc
LOCAL = timezone(timedelta(hours=-7), "PDT")
NOW = datetime(2026, 8, 2, 18, 8, tzinfo=UTC)


def observation(
    value: float = 2.0,
    *,
    source_kind: str = "three_hour_current_estimated",
    time_utc: datetime = datetime(2026, 8, 2, 18, 0, tzinfo=UTC),
    period_hours: int | None = 3,
    source_label: str = "NOAA test source",
    source_warning: str | None = None,
) -> KpObservation:
    return KpObservation(
        time_utc=time_utc,
        estimated_kp=value,
        kp_code=f"{value:.2f}",
        integer_kp=int(value),
        source_kind=source_kind,
        source_label=source_label,
        source_warning=source_warning,
        period_hours=period_hours,
    )


def snapshot_with_primary(value: float = 2.0, **observation_overrides) -> SpaceWeatherSnapshot:
    return SpaceWeatherSnapshot(
        fetched_at_utc=NOW,
        kp=observation(value, **observation_overrides),
    )


def alert(
    product_id: str,
    headline: str,
    *,
    issued: datetime,
    threshold: int | None = None,
    scale: str | None = None,
    valid_from: datetime | None = None,
    valid_to: datetime | None = None,
    message: str | None = None,
) -> OfficialAlert:
    return OfficialAlert(
        product_id=product_id,
        issue_time_utc=issued,
        headline=headline,
        message=message or f"Complete message for {product_id}",
        noaa_scale=scale,
        threshold_kp=threshold,
        valid_from_utc=valid_from,
        valid_to_utc=valid_to,
    )


class LandingPagePresentationTests(unittest.TestCase):
    def setUp(self):
        self.config = deepcopy(DEFAULT_CONFIG)

    def build(
        self,
        snapshot,
        *,
        now=NOW,
        completed=NOW,
        output_failures=(),
    ):
        return build_landing_page_state(
            snapshot,
            self.config,
            last_check_completed_at_utc=completed,
            now=now,
            local_tz=LOCAL,
            output_failures=output_failures,
        )

    def test_quiet_current(self):
        state = self.build(snapshot_with_primary(2.33))

        self.assertTrue(state.hero.available)
        self.assertEqual(state.hero.value, 2.33)
        self.assertEqual(state.hero.authority_label, "CURRENT 3-HOUR Kp ESTIMATE")
        self.assertEqual(state.hero.kp_class, 2)
        self.assertEqual(state.hero.g_level, 0)
        self.assertEqual(state.hero.g_label, "Below G1")
        self.assertFalse(state.operational_hold.active)
        self.assertFalse(state.active_warning.available)
        self.assertEqual(state.data_health.code, "CURRENT")

    def test_elevated_current_below_g1(self):
        state = self.build(snapshot_with_primary(4.33))

        self.assertEqual(state.hero.value_text, "4.33")
        self.assertEqual(state.hero.kp_class, 4)
        self.assertEqual(state.hero.g_label, "Below G1")
        self.assertEqual(state.hero.primary_color, kp_color_hex(4.33))

    def test_active_g1_uses_conventional_third_step_class(self):
        state = self.build(snapshot_with_primary(4.67))

        self.assertEqual(state.hero.kp_class, 5)
        self.assertEqual(state.hero.g_level, 1)
        self.assertEqual(state.hero.g_label, "G1 Minor")

    def test_active_g2_uses_conventional_third_step_class(self):
        state = self.build(snapshot_with_primary(5.67))

        self.assertEqual(state.hero.kp_class, 6)
        self.assertEqual(state.hero.g_level, 2)
        self.assertEqual(state.hero.g_label, "G2 Moderate")

    def test_current_with_stronger_hold_preserves_every_hero_semantic(self):
        snapshot = snapshot_with_primary(4.33)
        snapshot.hold_kp_class = 6
        snapshot.hold_reason = "active NOAA Kp 6 warning"
        baseline = self.build(snapshot_with_primary(4.33)).hero

        state = self.build(snapshot)

        self.assertEqual(state.hero.value, baseline.value)
        self.assertEqual(state.hero.value_text, baseline.value_text)
        self.assertEqual(state.hero.kp_class, baseline.kp_class)
        self.assertEqual(state.hero.g_level, baseline.g_level)
        self.assertEqual(state.hero.g_label, baseline.g_label)
        self.assertEqual(state.hero.interval_text, baseline.interval_text)
        self.assertEqual(state.hero.primary_color, baseline.primary_color)
        self.assertTrue(state.operational_hold.active)
        self.assertEqual(state.operational_hold.kp_class, 6)
        self.assertEqual(state.operational_hold.g_level, 2)
        self.assertEqual(state.operational_hold.g_label, "G2 Moderate")
        self.assertEqual(state.operational_hold.reason, "active NOAA Kp 6 warning")
        self.assertTrue(state.operational_hold.exceeds_hero_class)

    def test_completed_observation_fallback_has_explicit_authority(self):
        snapshot = snapshot_with_primary(
            5.33,
            source_kind="three_hour_observed",
            time_utc=datetime(2026, 8, 2, 15, 0, tzinfo=UTC),
        )

        state = self.build(snapshot)

        self.assertEqual(state.hero.value, 5.33)
        self.assertEqual(state.hero.authority_label, "LATEST OBSERVED PLANETARY Kp")
        self.assertFalse(state.hero.provisional)
        self.assertTrue(state.hero.drives_threshold_alerts)
        self.assertIn("08:00–11:00 PDT", state.hero.interval_text)

    def test_minute_only_fallback_is_provisional_and_non_alerting(self):
        snapshot = snapshot_with_primary(
            3.67,
            source_kind="minute_only",
            time_utc=NOW - timedelta(minutes=4),
            period_hours=None,
            source_warning="No three-hour authority",
        )

        state = self.build(snapshot)

        self.assertEqual(state.hero.authority_label, "DEVELOPING 1-MINUTE Kp")
        self.assertTrue(state.hero.provisional)
        self.assertFalse(state.hero.drives_threshold_alerts)
        self.assertEqual(state.hero.source_warning, "No three-hour authority")
        self.assertEqual(state.data_health.code, "DEGRADED")

    def test_stale_primary_uses_accepted_staleness_policy(self):
        later = datetime(2026, 8, 2, 21, 11, tzinfo=UTC)
        snapshot = snapshot_with_primary(3.0)
        snapshot.fetched_at_utc = later

        state = self.build(snapshot, now=later)

        self.assertTrue(state.hero.stale)
        self.assertEqual(state.data_health.code, "STALE")

    def test_partial_supporting_sources_preserve_fresh_primary(self):
        snapshot = snapshot_with_primary(3.0)
        snapshot.errors.update(
            {
                "minute_kp": "minute feed failed",
                "outlook": "outlook feed failed",
            }
        )

        state = self.build(snapshot)

        self.assertTrue(state.hero.available)
        self.assertEqual(state.hero.value, 3.0)
        self.assertEqual(state.data_health.code, "PARTIAL")
        self.assertIn("2 sources unavailable", state.data_health.text)
        self.assertEqual(state.developing_minute.detail, "minute feed failed")
        self.assertEqual(state.outlook.detail, "outlook feed failed")

    def test_offline_without_primary(self):
        snapshot = SpaceWeatherSnapshot(fetched_at_utc=NOW)
        snapshot.errors["kp"] = "No usable Kp authority"

        state = self.build(snapshot)

        self.assertFalse(state.hero.available)
        self.assertEqual(state.hero.value_text, "—")
        self.assertIsNone(state.hero.primary_color)
        self.assertEqual(state.data_health.code, "OFFLINE")

    def test_snapshot_kp_alone_owns_hero_when_all_supporting_values_differ(self):
        snapshot = snapshot_with_primary(3.33)
        snapshot.minute_kp = observation(
            8.0,
            source_kind="minute_estimate",
            time_utc=NOW - timedelta(minutes=1),
            period_hours=None,
        )
        snapshot.observed_kp = observation(
            1.0,
            source_kind="three_hour_observed",
            time_utc=datetime(2026, 8, 2, 15, 0, tzinfo=UTC),
        )
        snapshot.forecast = [ForecastPoint(NOW + timedelta(hours=1), 9.0, "predicted")]
        snapshot.alerts = [
            alert(
                "K07W",
                "WARNING: Kp 7",
                issued=NOW - timedelta(hours=1),
                threshold=7,
                scale="G3 - Strong",
                valid_from=NOW - timedelta(hours=1),
                valid_to=NOW + timedelta(hours=2),
            )
        ]
        snapshot.hold_kp_class = 8
        snapshot.hold_reason = "retained storm floor"

        with patch(
            "space_weather_monitor.noaa_client.select_operational_kp",
            side_effect=AssertionError("presentation must not select primary Kp"),
        ):
            state = self.build(snapshot)

        self.assertEqual(state.hero.value, 3.33)
        self.assertEqual(state.hero.kp_class, 3)
        self.assertEqual(state.hero.g_label, "Below G1")
        self.assertEqual(state.hero.primary_color, kp_color_hex(3.33))
        self.assertEqual(state.developing_minute.value, 8.0)
        self.assertEqual(state.completed_observation.value, 1.0)
        self.assertEqual(state.forecast_maximum.value, 9.0)
        self.assertEqual(state.active_warning.threshold_kp, 7)
        self.assertEqual(state.operational_hold.kp_class, 8)

    def test_strongest_active_warning_uses_accepted_helper_selection(self):
        snapshot = snapshot_with_primary(4.0)
        weak_newer = alert(
            "K05W",
            "WARNING: Kp 5",
            issued=NOW - timedelta(minutes=10),
            threshold=5,
            scale="G1 - Minor",
            valid_from=NOW - timedelta(hours=1),
            valid_to=NOW + timedelta(hours=2),
        )
        strong_older = alert(
            "K06W",
            "WARNING: Kp 6",
            issued=NOW - timedelta(hours=1),
            threshold=6,
            scale="G2 - Moderate",
            valid_from=NOW - timedelta(hours=1),
            valid_to=NOW + timedelta(hours=1),
            message="Complete strong warning",
        )
        expired_strongest = alert(
            "K07W",
            "WARNING: Kp 7",
            issued=NOW - timedelta(hours=3),
            threshold=7,
            valid_to=NOW - timedelta(seconds=1),
        )
        snapshot.alerts = [weak_newer, expired_strongest, strong_older]

        state = self.build(snapshot)

        self.assertTrue(state.active_warning.available)
        self.assertEqual(state.active_warning.product_id, "K06W")
        self.assertEqual(state.active_warning.threshold_kp, 6)
        self.assertEqual(state.active_warning.noaa_scale, "G2 - Moderate")
        self.assertEqual(state.active_warning.message, "Complete strong warning")
        self.assertEqual(state.active_warning.validity_end, NOW + timedelta(hours=1))

    def test_forecast_maximum_uses_accepted_24_hour_selection(self):
        snapshot = snapshot_with_primary(2.0)
        earliest_tied_max = ForecastPoint(NOW + timedelta(hours=2), 6.0, "estimated")
        snapshot.forecast = [
            ForecastPoint(NOW - timedelta(hours=1), 9.0, "predicted"),
            ForecastPoint(NOW + timedelta(hours=3), 6.0, "predicted"),
            earliest_tied_max,
            ForecastPoint(NOW + timedelta(hours=25), 8.0, "predicted"),
        ]

        state = self.build(snapshot)

        self.assertTrue(state.forecast_maximum.available)
        self.assertEqual(state.forecast_maximum.value, 6.0)
        self.assertEqual(state.forecast_maximum.forecast_kind, "estimated")
        self.assertEqual(state.forecast_maximum.forecast_start, earliest_tied_max.time_utc)
        self.assertEqual(state.forecast_maximum.g_label, "G2 Moderate")

    def test_upcoming_watch_qualifies_without_changing_hero(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.alerts = [
            alert(
                "WATA20",
                "WATCH: Geomagnetic Storm Category G2 Predicted",
                issued=NOW - timedelta(hours=1),
                scale="G2 - Moderate",
                valid_from=NOW + timedelta(hours=5),
                valid_to=NOW + timedelta(hours=12),
            )
        ]

        state = self.build(snapshot)

        self.assertTrue(state.current_watch.available)
        self.assertEqual(state.current_watch.product_id, "WATA20")
        self.assertEqual(state.hero.value, 2.0)

    def test_current_watch_qualifies_and_most_recent_issue_wins(self):
        snapshot = snapshot_with_primary(2.0)
        older = alert(
            "WATA10",
            "WATCH: Older",
            issued=NOW - timedelta(hours=2),
            valid_from=NOW - timedelta(hours=1),
            valid_to=NOW + timedelta(hours=2),
        )
        newer = alert(
            "WATA20",
            "WATCH: Newer",
            issued=NOW - timedelta(hours=1),
            valid_from=NOW - timedelta(minutes=30),
            valid_to=NOW + timedelta(hours=1),
        )
        snapshot.alerts = [older, newer]

        state = self.build(snapshot)

        self.assertEqual(state.current_watch.product_id, "WATA20")
        self.assertEqual(state.current_watch.headline, "WATCH: Newer")

    def test_expired_watch_is_excluded(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.alerts = [
            alert(
                "WATA20",
                "WATCH: Expired",
                issued=NOW - timedelta(days=1),
                valid_from=NOW - timedelta(hours=2),
                valid_to=NOW - timedelta(seconds=1),
            )
        ]

        self.assertFalse(self.build(snapshot).current_watch.available)

    def test_watch_without_valid_to_expires_after_three_days(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.alerts = [
            alert(
                "WATA20",
                "WATCH: No published end",
                issued=NOW - timedelta(days=3, seconds=1),
                valid_from=NOW - timedelta(days=2),
            )
        ]

        self.assertFalse(self.build(snapshot).current_watch.available)

        snapshot.alerts[0] = alert(
            "WATA20",
            "WATCH: No published end",
            issued=NOW - timedelta(days=2),
            valid_from=NOW - timedelta(days=1),
        )
        self.assertTrue(self.build(snapshot).current_watch.available)

    def test_outlook_categories_and_helper_cumulative_probabilities_are_preserved(self):
        snapshot = snapshot_with_primary(2.0)
        source_day = GeomagneticOutlookDay(
            date_utc=date(2026, 8, 3),
            active_probability=15,
            minor_storm_probability=25,
            moderate_storm_probability=35,
            strong_extreme_probability=10,
        )
        snapshot.outlook = GeomagneticOutlook(
            issued_at_utc=NOW - timedelta(hours=2),
            days=[source_day],
            source_url="https://example.invalid/outlook",
        )

        state = self.build(snapshot)
        day = state.outlook.days[0]

        self.assertEqual(day.active_probability, 15)
        self.assertEqual(day.minor_storm_probability, 25)
        self.assertEqual(day.moderate_storm_probability, 35)
        self.assertEqual(day.strong_extreme_probability, 10)
        self.assertEqual(
            (
                day.kp_ge_4_probability,
                day.kp_ge_5_probability,
                day.kp_ge_6_probability,
                day.kp_ge_7_probability,
            ),
            (
                source_day.cumulative_threshold_probabilities[4],
                source_day.cumulative_threshold_probabilities[5],
                source_day.cumulative_threshold_probabilities[6],
                source_day.cumulative_threshold_probabilities[7],
            ),
        )
        self.assertGreaterEqual(day.kp_ge_4_probability, day.kp_ge_5_probability)
        self.assertGreaterEqual(day.kp_ge_5_probability, day.kp_ge_6_probability)
        self.assertGreaterEqual(day.kp_ge_6_probability, day.kp_ge_7_probability)

    def test_latest_official_message_selection_is_deterministic(self):
        snapshot = snapshot_with_primary(2.0)
        same_issue = NOW - timedelta(minutes=5)
        product_a = alert("A", "ALERT: A", issued=same_issue, message="Message A")
        product_b = alert("B", "ALERT: B", issued=same_issue, message="Message B")
        older = alert("Z", "ALERT: Older", issued=NOW - timedelta(hours=1))
        snapshot.alerts = [product_b, older, product_a]
        original_order = list(snapshot.alerts)

        first = self.build(snapshot).official_message
        snapshot.alerts = [product_a, product_b, older]
        second = self.build(snapshot).official_message

        self.assertEqual(first.product_id, "B")
        self.assertEqual(second.product_id, "B")
        self.assertEqual(first.message, "Message B")
        self.assertEqual(original_order, [product_b, older, product_a])

    def test_all_presentation_dataclasses_and_collections_are_immutable(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.outlook = GeomagneticOutlook(
            issued_at_utc=NOW,
            days=[GeomagneticOutlookDay(date(2026, 8, 2), 10, 20, 30, 5)],
            source_url="test",
        )
        state = self.build(snapshot, output_failures=("speech failed",))
        presentation_classes = [
            value
            for value in vars(landing_page).values()
            if isinstance(value, type)
            and value.__module__ == landing_page.__name__
            and is_dataclass(value)
        ]

        self.assertTrue(presentation_classes)
        for presentation_class in presentation_classes:
            self.assertTrue(presentation_class.__dataclass_params__.frozen)
        self.assertIsInstance(state.outlook.days, tuple)
        self.assertIsInstance(state.data_health.output_failures, tuple)
        with self.assertRaises(FrozenInstanceError):
            state.hero.value = 9.0
        with self.assertRaises(FrozenInstanceError):
            state.data_health.code = "CURRENT"

    def test_explicit_local_timezone_controls_all_formatted_times(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.minute_kp = observation(
            2.33,
            source_kind="minute_estimate",
            time_utc=NOW - timedelta(minutes=8),
            period_hours=None,
        )
        snapshot.alerts = [
            alert(
                "K05W",
                "WARNING: Kp 5",
                issued=datetime(2026, 8, 2, 17, 0, tzinfo=UTC),
                threshold=5,
                valid_from=datetime(2026, 8, 2, 18, 0, tzinfo=UTC),
                valid_to=datetime(2026, 8, 2, 20, 0, tzinfo=UTC),
            )
        ]

        state = self.build(snapshot)

        self.assertEqual(state.hero.interval_text, "2026-08-02 11:00–14:00 PDT")
        self.assertEqual(state.developing_minute.timestamp_text, "2026-08-02 11:00 PDT")
        self.assertEqual(state.active_warning.issue_time_text, "2026-08-02 10:00 PDT")
        self.assertIn("2026-08-02 13:00 PDT", state.active_warning.validity_text)

    def test_explicit_now_controls_age_and_watch_validity(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.minute_kp = observation(
            2.0,
            source_kind="minute_estimate",
            time_utc=NOW - timedelta(minutes=8),
            period_hours=None,
        )
        snapshot.alerts = [
            alert(
                "WATA20",
                "WATCH: Timed",
                issued=NOW - timedelta(days=2),
            )
        ]

        at_now = self.build(snapshot, now=NOW)
        later = self.build(snapshot, now=NOW + timedelta(days=2))

        self.assertEqual(at_now.developing_minute.age, timedelta(minutes=8))
        self.assertEqual(at_now.developing_minute.age_text, "8m old")
        self.assertTrue(at_now.current_watch.available)
        self.assertFalse(later.current_watch.available)

    def test_checked_age_and_observation_age_use_separate_authorities(self):
        snapshot = snapshot_with_primary(2.0)
        snapshot.fetched_at_utc = NOW - timedelta(hours=2)
        snapshot.minute_kp = observation(
            2.0,
            source_kind="minute_estimate",
            time_utc=NOW - timedelta(minutes=8),
            period_hours=None,
        )

        state = self.build(
            snapshot,
            now=NOW + timedelta(seconds=12),
            completed=NOW,
        )

        self.assertIn("checked 12s ago", state.data_health.text)
        self.assertEqual(timedelta(minutes=8, seconds=12), state.developing_minute.age)
        self.assertEqual("8m old", state.developing_minute.age_text)

    def test_builder_does_not_mutate_snapshot_or_config(self):
        snapshot = snapshot_with_primary(3.0)
        snapshot.minute_kp = observation(
            4.0,
            source_kind="minute_estimate",
            time_utc=NOW - timedelta(minutes=1),
            period_hours=None,
        )
        snapshot.alerts = [alert("A", "ALERT: Test", issued=NOW)]
        snapshot_before = deepcopy(snapshot)
        config_before = deepcopy(self.config)

        self.build(snapshot, output_failures=("notification failed",))

        self.assertEqual(snapshot, snapshot_before)
        self.assertEqual(self.config, config_before)

    def test_output_failures_use_accepted_data_health_classification(self):
        state = self.build(
            snapshot_with_primary(2.0),
            output_failures=("speech failed", "notification failed", "speech failed"),
        )

        self.assertEqual(state.data_health.code, "DEGRADED")
        self.assertIn("output: speech failed", state.data_health.tooltip or "")
        self.assertEqual(
            state.data_health.output_failures,
            ("notification failed", "speech failed"),
        )

    def test_absent_optional_sources_have_deterministic_unavailable_states(self):
        first = self.build(snapshot_with_primary(2.0))
        second = self.build(snapshot_with_primary(2.0))

        self.assertEqual(first, second)
        self.assertFalse(first.developing_minute.available)
        self.assertFalse(first.completed_observation.available)
        self.assertFalse(first.active_warning.available)
        self.assertFalse(first.forecast_maximum.available)
        self.assertFalse(first.current_watch.available)
        self.assertFalse(first.outlook.available)
        self.assertFalse(first.official_message.available)

    def test_presentation_module_has_no_gtk_or_gi_dependency(self):
        syntax = ast.parse(inspect.getsource(landing_page))
        imported_modules = []
        for node in ast.walk(syntax):
            if isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.append(node.module)

        self.assertFalse(
            any(
                name == "gi"
                or name.startswith("gi.")
                or name == "Gtk"
                or name.startswith("Gtk.")
                for name in imported_modules
            )
        )

    def test_now_must_be_timezone_aware(self):
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            build_landing_page_state(
                snapshot_with_primary(2.0),
                self.config,
                last_check_completed_at_utc=NOW,
                now=NOW.replace(tzinfo=None),
                local_tz=LOCAL,
            )

    def test_completion_time_must_be_timezone_aware(self):
        with self.assertRaisesRegex(ValueError, "last_check_completed_at_utc"):
            build_landing_page_state(
                snapshot_with_primary(2.0),
                self.config,
                last_check_completed_at_utc=NOW.replace(tzinfo=None),
                now=NOW,
                local_tz=LOCAL,
            )


if __name__ == "__main__":
    unittest.main()
