from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

from space_weather_monitor.history_reader import (
    AUTHORITY_REVISION,
    NEW_EFFECTIVE_OBSERVATION,
    HistoricalKpRecord,
)
from space_weather_monitor.history_visualization import (
    MARKER_CIRCLE,
    MARKER_DIAMOND,
    MARKER_OUTLINE,
    MARKER_SOLID,
    build_history_visualization,
)


UTC = timezone.utc


def record(
    *,
    observation_hour: int = 18,
    kp: float = 4.67,
    disposition: str = NEW_EFFECTIVE_OBSERVATION,
    source_kind: str = "three_hour_current_estimated",
    period_hours: int | None = 3,
) -> HistoricalKpRecord:
    observation_time = datetime(2026, 8, 19, observation_hour, tzinfo=UTC)
    return HistoricalKpRecord(
        schema_id="kp_index.kp_history_record",
        schema_version=1,
        record_disposition=disposition,
        check_completed_at_utc=observation_time,
        snapshot_fetched_at_utc=observation_time,
        observation_time_utc=observation_time,
        period_hours=period_hours,
        period_end_utc=None,
        kp=kp,
        kp_class=5,
        g_level=0,
        g_label="Persisted label",
        source_kind=source_kind,
        source_label="Persisted source",
        source_url="https://example.test/persisted",
        drives_threshold_alerts=source_kind != "minute_only",
    )


class HistoryVisualizationTests(unittest.TestCase):
    def test_empty_input_produces_deterministic_explicit_empty_state(self) -> None:
        first = build_history_visualization(())
        second = build_history_visualization(())

        self.assertEqual(first, second)
        self.assertTrue(first.is_empty)
        self.assertEqual((), first.points)
        self.assertEqual((), first.segments)
        self.assertTrue(first.empty_message)

    def test_one_record_produces_one_point_and_no_segment(self) -> None:
        state = build_history_visualization((record(),))

        self.assertEqual(1, len(state.points))
        self.assertEqual((), state.segments)

    def test_multiple_records_are_ordered_by_observation_time(self) -> None:
        state = build_history_visualization(
            (record(observation_hour=18), record(observation_hour=12))
        )

        self.assertEqual([12, 18], [p.observation_time_utc.hour for p in state.points])

    def test_journal_index_is_stable_equal_timestamp_tie_breaker(self) -> None:
        state = build_history_visualization((record(kp=4.0), record(kp=5.0)))

        self.assertEqual([0, 1], [p.original_journal_index for p in state.points])
        self.assertEqual([4.0, 5.0], [p.kp for p in state.points])

    def test_input_sequence_is_not_mutated(self) -> None:
        records = [record(observation_hour=18), record(observation_hour=12)]
        before = list(records)

        build_history_visualization(records)

        self.assertEqual(before, records)
        self.assertIs(before[0], records[0])

    def test_builder_is_deterministic(self) -> None:
        records = (record(observation_hour=15), record(observation_hour=12))

        self.assertEqual(
            build_history_visualization(records),
            build_history_visualization(records),
        )

    def test_authority_revision_remains_a_separate_point(self) -> None:
        state = build_history_visualization(
            (
                record(kp=4.67),
                record(kp=5.0, disposition=AUTHORITY_REVISION),
            )
        )

        self.assertEqual(2, len(state.points))
        self.assertFalse(state.points[0].is_authority_revision)
        self.assertTrue(state.points[1].is_authority_revision)

    def test_same_timestamp_observation_and_revision_have_equal_x(self) -> None:
        state = build_history_visualization(
            (
                record(kp=4.67),
                record(kp=5.0, disposition=AUTHORITY_REVISION),
            )
        )

        self.assertEqual(state.points[0].normalized_x, state.points[1].normalized_x)

    def test_same_timestamp_records_are_centered_without_jitter(self) -> None:
        viewport_end = datetime(2026, 8, 20, 0, tzinfo=UTC)
        state = build_history_visualization(
            (record(kp=3.0), record(kp=4.0), record(kp=5.0)),
            preset="12h",
            viewport_end_utc=viewport_end,
        )

        self.assertEqual([0.5, 0.5, 0.5], [p.normalized_x for p in state.points])

    def test_same_timestamp_different_kp_values_have_different_y(self) -> None:
        state = build_history_visualization((record(kp=4.67), record(kp=5.0)))

        self.assertNotEqual(state.points[0].normalized_y, state.points[1].normalized_y)

    def test_minute_only_is_explicit_and_uses_outline_marker(self) -> None:
        state = build_history_visualization(
            (record(source_kind="minute_only", period_hours=None),)
        )
        point = state.points[0]

        self.assertTrue(point.is_minute_only)
        self.assertEqual(MARKER_OUTLINE, point.marker_fill)
        self.assertFalse(point.is_ordinary_observation)

    def test_ordinary_and_revision_markers_are_distinguishable(self) -> None:
        state = build_history_visualization(
            (record(), record(disposition=AUTHORITY_REVISION))
        )

        self.assertEqual(MARKER_CIRCLE, state.points[0].marker_shape)
        self.assertEqual(MARKER_DIAMOND, state.points[1].marker_shape)
        self.assertEqual(MARKER_SOLID, state.points[0].marker_fill)

    def test_revision_and_minute_only_facts_are_both_represented(self) -> None:
        state = build_history_visualization(
            (
                record(
                    disposition=AUTHORITY_REVISION,
                    source_kind="minute_only",
                    period_hours=None,
                ),
            )
        )
        point = state.points[0]

        self.assertTrue(point.is_authority_revision)
        self.assertTrue(point.is_minute_only)
        self.assertEqual(MARKER_DIAMOND, point.marker_shape)
        self.assertEqual(MARKER_OUTLINE, point.marker_fill)

    def test_minute_only_distinction_does_not_depend_on_period_hours(self) -> None:
        unavailable_period = record(
            source_kind="three_hour_current_observed",
            period_hours=None,
        )
        state = build_history_visualization((unavailable_period,))

        self.assertFalse(state.points[0].is_minute_only)
        self.assertEqual(MARKER_SOLID, state.points[0].marker_fill)

    def test_stored_kp_is_preserved_as_factual_numeric_value(self) -> None:
        state = build_history_visualization((record(kp=4.666666666666667),))

        self.assertEqual(4.666666666666667, state.points[0].kp)

    def test_vertical_placement_does_not_require_class_or_g_fields(self) -> None:
        minimal = SimpleNamespace(
            observation_time_utc=datetime(2026, 8, 19, 18, tzinfo=UTC),
            kp=5.25,
            record_disposition=NEW_EFFECTIVE_OBSERVATION,
            source_kind="three_hour_current_observed",
        )

        state = build_history_visualization((minimal,))

        self.assertEqual(5.25, state.points[0].kp)
        self.assertEqual(5.25 / 9.0, state.points[0].normalized_y)

    def test_segments_reference_only_actual_points(self) -> None:
        state = build_history_visualization(
            (record(observation_hour=12), record(observation_hour=15))
        )
        segment = state.segments[0]

        self.assertIs(state.points[0], segment.start)
        self.assertIs(state.points[1], segment.end)

    def test_no_intermediate_or_synthetic_points_are_created(self) -> None:
        records = tuple(record(observation_hour=hour) for hour in (12, 15, 18))
        state = build_history_visualization(records)

        self.assertEqual(len(records), len(state.points))
        self.assertEqual(len(records) - 1, len(state.segments))
        self.assertEqual([0, 1, 2], [p.original_journal_index for p in state.points])

    def test_segments_follow_chronological_resolved_order(self) -> None:
        state = build_history_visualization(
            (
                record(observation_hour=18),
                record(observation_hour=12),
                record(observation_hour=15),
            )
        )

        self.assertEqual(
            [(12, 15), (15, 18)],
            [
                (segment.start.observation_time_utc.hour, segment.end.observation_time_utc.hour)
                for segment in state.segments
            ],
        )

    def test_nonchronological_journal_input_remains_unchanged(self) -> None:
        records = [record(observation_hour=18), record(observation_hour=12)]
        state = build_history_visualization(records)

        self.assertEqual([18, 12], [item.observation_time_utc.hour for item in records])
        self.assertEqual([1, 0], [point.original_journal_index for point in state.points])

    def test_wider_timestamp_range_maps_deterministically(self) -> None:
        viewport_end = datetime(2026, 8, 19, 18, tzinfo=UTC)
        state = build_history_visualization(
            tuple(record(observation_hour=hour) for hour in (12, 15, 18)),
            preset="12h",
            viewport_end_utc=viewport_end,
        )

        self.assertEqual([0.5, 0.75, 1.0], [p.normalized_x for p in state.points])
        self.assertEqual("observation_time_utc", state.x_axis_authority)

    def test_marker_density_does_not_change_factual_points(self) -> None:
        from space_weather_monitor.history_visualization import marker_scale

        item = record()
        recent = build_history_visualization((item,), preset="6h")
        extended = build_history_visualization((item,), preset="27d")
        self.assertGreater(marker_scale(recent, 800), marker_scale(extended, 800))
        self.assertGreater(marker_scale(extended, 800), marker_scale(extended, 100))
        self.assertEqual(recent.points[0].kp, extended.points[0].kp)
        self.assertEqual(1, len(extended.points))

    def test_visual_scale_expands_and_retains_all_finite_stored_kp(self) -> None:
        state = build_history_visualization(
            (record(kp=-1e308), record(kp=1e308))
        )

        self.assertEqual(2, len(state.points))
        self.assertEqual(-1e308, state.kp_scale_min)
        self.assertEqual(1e308, state.kp_scale_max)
        self.assertEqual([0.0, 1.0], [point.normalized_y for point in state.points])
        self.assertEqual("kp", state.y_axis_authority)

    def test_stored_classification_changes_do_not_change_vertical_position(self) -> None:
        first = record(kp=4.0)
        second = replace(first, kp_class=9, g_level=5, g_label="Different stored label")

        first_state = build_history_visualization((first,))
        second_state = build_history_visualization((second,))

        self.assertEqual(first_state.points[0].normalized_y, second_state.points[0].normalized_y)


if __name__ == "__main__":
    unittest.main()
