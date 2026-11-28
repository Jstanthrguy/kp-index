from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from space_weather_monitor.history_reader import (
    AUTHORITY_REVISION,
    NEW_EFFECTIVE_OBSERVATION,
    HistoricalKpRecord,
)
from space_weather_monitor.history_visualization import (
    ALL_HISTORY_VIEW,
    DEFAULT_HISTORY_PRESET,
    HISTORY_PRESETS,
    HISTORY_VIEW_OPTIONS,
    build_history_visualization,
    history_preset_available,
    navigation_end,
    history_axis_ticks,
    visible_journal_indices,
    viewport_end_for_start,
    viewport_start_for_end,
)


UTC = timezone.utc


def record(
    when: datetime,
    *,
    kp: float = 3.0,
    disposition: str = NEW_EFFECTIVE_OBSERVATION,
    source_kind: str = "three_hour_current_estimated",
    period_hours: int | None = 3,
) -> HistoricalKpRecord:
    return HistoricalKpRecord(
        schema_id="kp_index.kp_history_record",
        schema_version=1,
        record_disposition=disposition,
        check_completed_at_utc=when,
        snapshot_fetched_at_utc=when,
        observation_time_utc=when,
        period_hours=period_hours,
        period_end_utc=(
            None
            if period_hours is None
            else when + timedelta(hours=period_hours)
        ),
        kp=kp,
        kp_class=3,
        g_level=0,
        g_label="Below G1",
        source_kind=source_kind,
        source_label="Persisted source",
        source_url="https://example.test/persisted",
        drives_threshold_alerts=source_kind != "minute_only",
    )


class HistoryViewportTests(unittest.TestCase):
    def test_accepted_presets_and_default_are_exact(self) -> None:
        self.assertEqual(
            (
                "6h",
                "12h",
                "24h",
                "48h",
                "72h",
                "7d",
                "14d",
                "27d",
                "30d",
                "90d",
                "6m",
                "1y",
                "3y",
                "5y",
                "10y",
            ),
            HISTORY_PRESETS,
        )
        self.assertEqual("48h", DEFAULT_HISTORY_PRESET)

    def test_fixed_duration_presets_are_exact(self) -> None:
        end = datetime(2026, 8, 30, 3, tzinfo=UTC)
        expected = {
            "6h": timedelta(hours=6),
            "12h": timedelta(hours=12),
            "24h": timedelta(hours=24),
            "48h": timedelta(hours=48),
            "72h": timedelta(hours=72),
            "7d": timedelta(days=7),
            "14d": timedelta(days=14),
            "27d": timedelta(days=27),
            "30d": timedelta(days=30),
            "90d": timedelta(days=90),
        }

        for preset, duration in expected.items():
            with self.subTest(preset=preset):
                start = viewport_start_for_end(end, preset)
                self.assertEqual(duration, end - start)
                self.assertEqual(
                    end,
                    viewport_end_for_start(start, preset),
                )

    def test_27_day_navigation_is_exact_and_reversible(self) -> None:
        anchor = datetime(2026, 11, 27, 17, 45, tzinfo=UTC)
        self.assertEqual(anchor - timedelta(hours=648), navigation_end(anchor, "27d", 1))
        self.assertEqual(anchor - timedelta(days=54), navigation_end(anchor, "27d", 2))
        self.assertEqual(anchor, navigation_end(anchor, "27d", 0))
        with self.assertRaises(ValueError):
            navigation_end(anchor, "27d", -1)

    def test_calendar_navigation_is_contiguous_and_reversible(self) -> None:
        anchor = datetime(2026, 8, 31, 3, tzinfo=UTC)
        self.assertEqual(datetime(2026, 2, 28, 3, tzinfo=UTC), navigation_end(anchor, "6m", 1))
        self.assertEqual(datetime(2025, 8, 28, 3, tzinfo=UTC), navigation_end(anchor, "6m", 2))
        self.assertEqual(navigation_end(anchor, "6m", 2),
                         viewport_start_for_end(navigation_end(anchor, "6m", 1), "6m"))
        self.assertEqual(anchor, navigation_end(anchor, "6m", 0))

    def test_axis_ticks_are_interior_and_ordered(self) -> None:
        end = datetime(2026, 11, 27, 17, 45, tzinfo=UTC)
        for preset in HISTORY_PRESETS:
            with self.subTest(preset=preset):
                ticks = history_axis_ticks(viewport_start_for_end(end, preset), end, 800)
                self.assertTrue(ticks)
                self.assertTrue(all(0 < x < 1 for x, _ in ticks))
                self.assertEqual(sorted(ticks), list(ticks))
        self.assertEqual((), history_axis_ticks(end, end, 800))
        self.assertTrue(history_axis_ticks(end - timedelta(days=120), end, 10))

    def test_interval_table_indices_keep_journal_order(self) -> None:
        end = datetime(2026, 11, 27, tzinfo=UTC)
        records = (record(end), record(end - timedelta(days=30)),
                   record(end - timedelta(days=1)), record(end))
        state = build_history_visualization(records, preset="27d", viewport_end_utc=end)
        self.assertEqual((0, 2, 3), visible_journal_indices(state))
        self.assertEqual((0, 1, 2, 3), visible_journal_indices(
            build_history_visualization(records, preset="All")
        ))

    def test_calendar_presets_are_deterministic(self) -> None:
        end = datetime(2026, 8, 15, 3, tzinfo=UTC)
        expected = {
            "6m": datetime(2026, 2, 15, 3, tzinfo=UTC),
            "1y": datetime(2025, 8, 15, 3, tzinfo=UTC),
            "3y": datetime(2023, 8, 15, 3, tzinfo=UTC),
            "5y": datetime(2021, 8, 15, 3, tzinfo=UTC),
            "10y": datetime(2016, 8, 15, 3, tzinfo=UTC),
        }

        for preset, expected_start in expected.items():
            with self.subTest(preset=preset):
                self.assertEqual(
                    expected_start,
                    viewport_start_for_end(end, preset),
                )

    def test_calendar_end_of_month_clamps(self) -> None:
        end = datetime(2026, 8, 31, 3, tzinfo=UTC)
        self.assertEqual(
            datetime(2026, 2, 28, 3, tzinfo=UTC),
            viewport_start_for_end(end, "6m"),
        )

        leap_end = datetime(2024, 2, 29, 3, tzinfo=UTC)
        self.assertEqual(
            datetime(2023, 2, 28, 3, tzinfo=UTC),
            viewport_start_for_end(leap_end, "1y"),
        )

    def test_default_model_without_explicit_end_is_latest_persisted_48h(self) -> None:
        first = datetime(2026, 8, 1, 0, tzinfo=UTC)
        latest = datetime(2026, 8, 30, 3, tzinfo=UTC)

        state = build_history_visualization(
            (record(first), record(latest)),
        )

        self.assertEqual("48h", state.selected_preset)
        self.assertEqual(latest, state.viewport_end_utc)
        self.assertEqual(
            latest - timedelta(hours=48),
            state.viewport_start_utc,
        )

    def test_named_preset_remains_exact_when_retained_history_is_short(self) -> None:
        earliest = datetime(2026, 8, 20, 15, tzinfo=UTC)
        latest = datetime(2026, 8, 30, 3, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(earliest),
                record(latest),
            ),
            preset="14d",
            viewport_end_utc=latest,
        )

        self.assertEqual(
            latest - timedelta(days=14),
            state.viewport_start_utc,
        )
        self.assertEqual(latest, state.viewport_end_utc)
        self.assertGreater(state.points[0].normalized_x, 0.0)
        self.assertEqual(1.0, state.points[-1].normalized_x)

    def test_preset_availability_requires_complete_retained_span(self) -> None:
        earliest = datetime(2026, 8, 20, 15, tzinfo=UTC)
        latest = datetime(2026, 8, 30, 3, tzinfo=UTC)

        self.assertTrue(
            history_preset_available(
                earliest,
                latest,
                "7d",
            )
        )
        self.assertFalse(
            history_preset_available(
                earliest,
                latest,
                "14d",
            )
        )
        self.assertFalse(
            history_preset_available(
                earliest,
                latest,
                "30d",
            )
        )
        self.assertFalse(
            history_preset_available(
                earliest,
                latest,
                "6m",
            )
        )

    def test_short_term_presets_remain_available_when_history_is_short(self) -> None:
        latest = datetime(2026, 9, 5, 12, tzinfo=UTC)
        retained_start = latest - timedelta(minutes=1)

        for preset, hours in (
            ("6h", 6),
            ("12h", 12),
            ("24h", 24),
            ("48h", 48),
            ("72h", 72),
        ):
            with self.subTest(preset=preset):
                self.assertTrue(
                    history_preset_available(
                        retained_start,
                        latest,
                        preset,
                    )
                )

                expected_start = latest - timedelta(hours=hours)

                self.assertEqual(
                    expected_start,
                    viewport_start_for_end(
                        latest,
                        preset,
                    ),
                )
                self.assertEqual(
                    latest,
                    viewport_end_for_start(
                        expected_start,
                        preset,
                    ),
                )

    def test_short_term_view_preserves_missing_leading_coverage(self) -> None:
        end = datetime(2026, 9, 5, 12, tzinfo=UTC)
        retained = end - timedelta(hours=10)

        state = build_history_visualization(
            (record(retained), record(end)),
            preset="48h",
            viewport_end_utc=end,
        )

        self.assertEqual(
            end - timedelta(hours=48),
            state.viewport_start_utc,
        )
        self.assertEqual(end, state.viewport_end_utc)
        self.assertGreater(state.points[0].normalized_x, 0.0)
        self.assertEqual(1.0, state.points[-1].normalized_x)

    def test_present_endpoint_can_extend_beyond_latest_observation(self) -> None:
        latest_observation = datetime(2026, 9, 5, 6, tzinfo=UTC)
        present = datetime(2026, 9, 5, 12, tzinfo=UTC)

        state = build_history_visualization(
            (record(latest_observation),),
            preset="48h",
            viewport_end_utc=present,
        )

        self.assertEqual(
            present - timedelta(hours=48),
            state.viewport_start_utc,
        )
        self.assertEqual(present, state.viewport_end_utc)
        self.assertLess(state.points[-1].normalized_x, 1.0)

    def test_all_view_uses_entire_retained_history_width(self) -> None:
        earliest = datetime(2026, 8, 20, 15, tzinfo=UTC)
        latest = datetime(2026, 8, 30, 3, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(earliest),
                record(latest),
            ),
            preset=ALL_HISTORY_VIEW,
        )

        self.assertEqual(earliest, state.viewport_start_utc)
        self.assertEqual(latest, state.viewport_end_utc)
        self.assertEqual(
            [0.0, 1.0],
            [point.normalized_x for point in state.points],
        )

    def test_all_view_is_separate_from_named_time_presets(self) -> None:
        self.assertEqual(
            HISTORY_PRESETS + ("All",),
            HISTORY_VIEW_OPTIONS,
        )
        self.assertNotIn("All", HISTORY_PRESETS)

    def test_shorter_preset_retains_exact_nominal_time_span(self) -> None:
        retained_start = datetime(2026, 8, 20, 15, tzinfo=UTC)
        latest = datetime(2026, 8, 30, 3, tzinfo=UTC)
        seven_day_start = latest - timedelta(days=7)

        state = build_history_visualization(
            (
                record(retained_start),
                record(seven_day_start),
                record(latest),
            ),
            preset="7d",
            viewport_end_utc=latest,
        )

        self.assertEqual(
            seven_day_start,
            state.viewport_start_utc,
        )
        self.assertEqual(
            latest,
            state.viewport_end_utc,
        )
        self.assertEqual(
            [seven_day_start, latest],
            [point.observation_time_utc for point in state.points],
        )
        self.assertEqual(
            [0.0, 1.0],
            [point.normalized_x for point in state.points],
        )

    def test_x_position_uses_viewport_time_not_visible_record_span(self) -> None:
        end = datetime(2026, 8, 30, 0, tzinfo=UTC)
        retained_before_viewport = end - timedelta(hours=24)
        middle = end - timedelta(hours=6)

        state = build_history_visualization(
            (
                record(retained_before_viewport),
                record(middle),
                record(end),
            ),
            preset="12h",
            viewport_end_utc=end,
        )

        self.assertEqual(
            [middle, end],
            [point.observation_time_utc for point in state.points],
        )
        self.assertEqual(
            [0.5, 1.0],
            [point.normalized_x for point in state.points],
        )

    def test_points_outside_viewport_are_not_rendered(self) -> None:
        end = datetime(2026, 8, 30, 0, tzinfo=UTC)
        outside = end - timedelta(hours=15)
        inside = end - timedelta(hours=3)

        state = build_history_visualization(
            (record(outside), record(inside), record(end)),
            preset="12h",
            viewport_end_utc=end,
        )

        self.assertEqual(
            [inside, end],
            [point.observation_time_utc for point in state.points],
        )

    def test_points_on_both_viewport_boundaries_are_included(self) -> None:
        end = datetime(2026, 8, 30, 0, tzinfo=UTC)
        start = end - timedelta(hours=12)

        state = build_history_visualization(
            (record(start), record(end)),
            preset="12h",
            viewport_end_utc=end,
        )

        self.assertEqual([0.0, 1.0], [p.normalized_x for p in state.points])

    def test_empty_selected_interval_is_not_global_empty_message(self) -> None:
        persisted = datetime(2026, 8, 20, 0, tzinfo=UTC)
        future_end = datetime(2026, 8, 30, 0, tzinfo=UTC)

        state = build_history_visualization(
            (record(persisted),),
            preset="12h",
            viewport_end_utc=future_end,
        )

        self.assertTrue(state.is_empty)
        self.assertEqual((), state.points)
        self.assertEqual(
            "No accepted history in this interval.",
            state.empty_message,
        )
        self.assertIsNotNone(state.observation_start_utc)

    def test_empty_short_term_interval_retains_present_anchored_bounds(self) -> None:
        present = datetime(2026, 9, 5, 12, tzinfo=UTC)

        state = build_history_visualization(
            (),
            preset="48h",
            viewport_end_utc=present,
        )

        self.assertTrue(state.is_empty)
        self.assertEqual((), state.points)
        self.assertEqual(
            present - timedelta(hours=48),
            state.viewport_start_utc,
        )
        self.assertEqual(
            present,
            state.viewport_end_utc,
        )
        self.assertEqual(
            "No accepted history in this interval.",
            state.empty_message,
        )
        self.assertIsNone(state.observation_start_utc)
        self.assertIsNone(state.observation_end_utc)

    def test_contiguous_three_hour_periods_are_connected(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)
        records = tuple(
            record(base + timedelta(hours=hours))
            for hours in (0, 3, 6)
        )

        state = build_history_visualization(
            records,
            preset="12h",
            viewport_end_utc=base + timedelta(hours=6),
        )

        inter_period = [
            (
                segment.start.observation_time_utc,
                segment.end.observation_time_utc,
            )
            for segment in state.segments
            if (
                segment.start.observation_time_utc
                != segment.end.observation_time_utc
            )
        ]

        self.assertEqual(
            [
                (base, base + timedelta(hours=3)),
                (
                    base + timedelta(hours=3),
                    base + timedelta(hours=6),
                ),
            ],
            inter_period,
        )

    def test_one_missing_period_breaks_line(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(base),
                record(base + timedelta(hours=3)),
                record(base + timedelta(hours=9)),
            ),
            preset="12h",
            viewport_end_utc=base + timedelta(hours=9),
        )

        inter_period = [
            (
                segment.start.observation_time_utc,
                segment.end.observation_time_utc,
            )
            for segment in state.segments
            if (
                segment.start.observation_time_utc
                != segment.end.observation_time_utc
            )
        ]

        self.assertEqual(
            [(base, base + timedelta(hours=3))],
            inter_period,
        )

    def test_twelve_hour_gap_remains_disconnected(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(base),
                record(base + timedelta(hours=12)),
            ),
            preset="24h",
            viewport_end_utc=base + timedelta(hours=12),
        )

        self.assertEqual((), state.segments)

    def test_same_timestamp_multiplicity_does_not_create_false_periods(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)
        next_period = base + timedelta(hours=3)

        state = build_history_visualization(
            (
                record(
                    base,
                    kp=3.0,
                    source_kind="three_hour_current_estimated",
                ),
                record(
                    base,
                    kp=4.0,
                    disposition=AUTHORITY_REVISION,
                    source_kind="three_hour_current_estimated",
                ),
                record(
                    base,
                    kp=3.33,
                    source_kind="three_hour_observed",
                ),
                record(next_period, kp=2.67),
            ),
            preset="12h",
            viewport_end_utc=next_period,
        )

        base_points = [
            point
            for point in state.points
            if point.observation_time_utc == base
        ]
        self.assertEqual(3, len(base_points))
        self.assertEqual(
            1,
            len({point.normalized_x for point in base_points}),
        )

        inter_period = [
            segment
            for segment in state.segments
            if (
                segment.start.observation_time_utc
                != segment.end.observation_time_utc
            )
        ]
        self.assertEqual(1, len(inter_period))
        self.assertEqual(base, inter_period[0].start.observation_time_utc)
        self.assertEqual(
            next_period,
            inter_period[0].end.observation_time_utc,
        )

    def test_multiple_new_observations_same_timestamp_are_one_period(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)
        next_period = base + timedelta(hours=3)

        state = build_history_visualization(
            (
                record(
                    base,
                    kp=3.0,
                    source_kind="three_hour_current_estimated",
                ),
                record(
                    base,
                    kp=2.67,
                    source_kind="three_hour_observed",
                ),
                record(next_period),
            ),
            preset="12h",
            viewport_end_utc=next_period,
        )

        inter_period = [
            segment
            for segment in state.segments
            if (
                segment.start.observation_time_utc
                != segment.end.observation_time_utc
            )
        ]
        self.assertEqual(1, len(inter_period))

    def test_minute_only_fact_does_not_bridge_three_hour_gap(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(base),
                record(
                    base + timedelta(hours=3),
                    source_kind="minute_only",
                    period_hours=None,
                ),
                record(base + timedelta(hours=6)),
            ),
            preset="12h",
            viewport_end_utc=base + timedelta(hours=6),
        )

        self.assertEqual(3, len(state.points))
        self.assertTrue(state.points[1].is_minute_only)

        inter_period = [
            segment
            for segment in state.segments
            if (
                segment.start.observation_time_utc
                != segment.end.observation_time_utc
            )
        ]
        self.assertEqual([], inter_period)

    def test_minute_only_fact_does_not_interrupt_valid_three_hour_continuity(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(base),
                record(
                    base + timedelta(hours=1),
                    source_kind="minute_only",
                    period_hours=None,
                ),
                record(base + timedelta(hours=3)),
            ),
            preset="12h",
            viewport_end_utc=base + timedelta(hours=3),
        )

        inter_period = [
            segment
            for segment in state.segments
            if (
                segment.start.observation_time_utc
                != segment.end.observation_time_utc
            )
        ]

        self.assertEqual(1, len(inter_period))
        self.assertEqual(base, inter_period[0].start.observation_time_utc)
        self.assertEqual(
            base + timedelta(hours=3),
            inter_period[0].end.observation_time_utc,
        )

    def test_no_synthetic_viewport_boundary_points_are_created(self) -> None:
        end = datetime(2026, 8, 30, 0, tzinfo=UTC)
        factual = end - timedelta(hours=3)

        state = build_history_visualization(
            (record(factual),),
            preset="12h",
            viewport_end_utc=end,
        )

        self.assertEqual(1, len(state.points))
        self.assertEqual(factual, state.points[0].observation_time_utc)

    def test_every_segment_endpoint_is_a_rendered_factual_point(self) -> None:
        base = datetime(2026, 8, 30, 0, tzinfo=UTC)

        state = build_history_visualization(
            (
                record(base),
                record(
                    base,
                    kp=4.0,
                    disposition=AUTHORITY_REVISION,
                ),
                record(base + timedelta(hours=3)),
            ),
            preset="12h",
            viewport_end_utc=base + timedelta(hours=3),
        )

        rendered_ids = {id(point) for point in state.points}

        for segment in state.segments:
            self.assertIn(id(segment.start), rendered_ids)
            self.assertIn(id(segment.end), rendered_ids)


if __name__ == "__main__":
    unittest.main()
