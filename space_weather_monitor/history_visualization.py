from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Sequence

from .history_reader import AUTHORITY_REVISION, HistoricalKpRecord


MARKER_CIRCLE = "circle"
MARKER_DIAMOND = "diamond"
MARKER_SOLID = "solid"
MARKER_OUTLINE = "outline"

SHORT_TERM_HISTORY_PRESETS = (
    "6h",
    "12h",
    "24h",
    "48h",
    "72h",
)

HISTORY_PRESETS = SHORT_TERM_HISTORY_PRESETS + (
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
)
ALL_HISTORY_VIEW = "All"
HISTORY_VIEW_OPTIONS = HISTORY_PRESETS + (ALL_HISTORY_VIEW,)
DEFAULT_HISTORY_PRESET = "48h"

_FIXED_PRESET_DURATIONS = {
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

_CALENDAR_PRESET_MONTHS = {
    "6m": 6,
    "1y": 12,
    "3y": 36,
    "5y": 60,
    "10y": 120,
}


@dataclass(frozen=True)
class HistoryPlotPoint:
    """One persisted historical fact positioned for chronological display."""

    original_journal_index: int
    observation_time_utc: datetime
    period_hours: int | None
    kp: float
    record_disposition: str
    source_kind: str
    is_ordinary_observation: bool
    is_authority_revision: bool
    is_minute_only: bool
    marker_shape: str
    marker_fill: str
    normalized_x: float
    normalized_y: float


@dataclass(frozen=True)
class HistoryPlotSegment:
    """A visual connection whose endpoints are both persisted facts."""

    start: HistoryPlotPoint
    end: HistoryPlotPoint


@dataclass(frozen=True)
class HistoryVisualizationState:
    """Resolved, immutable factual chart presentation state."""

    points: tuple[HistoryPlotPoint, ...]
    segments: tuple[HistoryPlotSegment, ...]
    observation_start_utc: datetime | None
    observation_end_utc: datetime | None
    viewport_start_utc: datetime | None
    viewport_end_utc: datetime | None
    selected_preset: str
    kp_scale_min: float
    kp_scale_max: float
    is_empty: bool
    empty_message: str
    x_axis_authority: str = "observation_time_utc"
    y_axis_authority: str = "kp"
    connection_meaning: str = "supported persisted historical continuity"


def _require_preset(preset: str) -> None:
    if preset not in HISTORY_PRESETS:
        raise ValueError(f"unsupported history preset: {preset}")


def _shift_calendar_months(value: datetime, months: int) -> datetime:
    month_index = value.year * 12 + (value.month - 1) + months
    target_year, target_month_zero = divmod(month_index, 12)
    target_month = target_month_zero + 1
    target_day = min(
        value.day,
        calendar.monthrange(target_year, target_month)[1],
    )
    return datetime(
        target_year,
        target_month,
        target_day,
        value.hour,
        value.minute,
        value.second,
        value.microsecond,
        tzinfo=value.tzinfo,
        fold=value.fold,
    )


def viewport_start_for_end(
    viewport_end_utc: datetime,
    preset: str,
) -> datetime:
    """Return the deterministic UTC start bound for one named viewport."""
    _require_preset(preset)

    fixed = _FIXED_PRESET_DURATIONS.get(preset)
    if fixed is not None:
        return viewport_end_utc - fixed

    return _shift_calendar_months(
        viewport_end_utc,
        -_CALENDAR_PRESET_MONTHS[preset],
    )


def viewport_end_for_start(
    viewport_start_utc: datetime,
    preset: str,
) -> datetime:
    """Return the deterministic UTC end bound for one named viewport."""
    _require_preset(preset)

    fixed = _FIXED_PRESET_DURATIONS.get(preset)
    if fixed is not None:
        return viewport_start_utc + fixed

    return _shift_calendar_months(
        viewport_start_utc,
        _CALENDAR_PRESET_MONTHS[preset],
    )


def navigation_end(anchor_utc: datetime, preset: str, pages_back: int) -> datetime:
    """Page from a fixed present anchor using contiguous calendar boundaries."""
    _require_preset(preset)
    if pages_back < 0:
        raise ValueError("negative history page")
    fixed = _FIXED_PRESET_DURATIONS.get(preset)
    if fixed is not None:
        return anchor_utc - pages_back * fixed
    end = anchor_utc
    for _ in range(pages_back):
        end = viewport_start_for_end(end, preset)
    return end


def history_axis_ticks(
    start: datetime, end: datetime, plot_width: float,
) -> tuple[tuple[float, str], ...]:
    """Interior UTC ticks, aligned to clock or calendar boundaries."""
    if end <= start:
        return ()
    target = max(2, int(plot_width / 110))
    span = end - start
    ticks: list[tuple[float, str]] = []
    if span <= timedelta(days=120):
        steps = (1, 2, 3, 6, 12, 24, 48, 72, 168, 336, 672, 1344, 2016)
        step = timedelta(hours=next(
            h for h in steps if timedelta(hours=h) >= span / target
        ))
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        tick = epoch + ((start - epoch) // step + 1) * step
        pattern = "%m-%d %H:%M" if step < timedelta(days=1) else "%Y-%m-%d"
        while tick < end:
            ticks.append((_time_coordinate(tick, start, end), tick.strftime(pattern)))
            tick += step
    else:
        months = span.days / 30.44
        stride = next((n for n in (1, 2, 3, 6, 12, 24, 60, 120)
                       if n >= months / target), 120)
        first = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
        tick = _shift_calendar_months(first, 1)
        while tick < end:
            ticks.append((_time_coordinate(tick, start, end), tick.strftime("%Y-%m")))
            tick = _shift_calendar_months(tick, stride)
    return tuple(ticks)


def visible_journal_indices(state: HistoryVisualizationState) -> tuple[int, ...]:
    """Keep original journal order and exact record identity within the plot."""
    return tuple(sorted(point.original_journal_index for point in state.points))


def marker_scale(state: HistoryVisualizationState, plot_width: float) -> float:
    """Shrink markers based on unique-time density and viewport duration."""
    if not state.points:
        return 1.0
    count = len({point.observation_time_utc for point in state.points})
    spacing = plot_width / max(1, count)
    if state.viewport_start_utc is not None and state.viewport_end_utc is not None:
        periods = (state.viewport_end_utc - state.viewport_start_utc) / timedelta(hours=3)
        spacing = min(spacing, plot_width / max(1, periods))
    return max(0.12, min(0.65, spacing / 24.0))


def history_preset_available(
    earliest_observation_utc: datetime,
    latest_observation_utc: datetime,
    preset: str,
) -> bool:
    """Return whether one named preset is selectable from retained history."""
    _require_preset(preset)

    # Short-term views describe a requested time interval, not an amount
    # of retained chronology. Missing chronology remains visible as
    # unavailable coverage rather than disabling the requested view.
    if preset in SHORT_TERM_HISTORY_PRESETS:
        return True

    return (
        viewport_start_for_end(
            latest_observation_utc,
            preset,
        )
        >= earliest_observation_utc
    )


def _timedelta_microseconds(value: timedelta) -> int:
    return (
        value.days * 86_400_000_000
        + value.seconds * 1_000_000
        + value.microseconds
    )


def _time_coordinate(
    observation_time: datetime,
    start_time: datetime,
    end_time: datetime,
) -> float:
    if start_time == end_time:
        return 0.5
    offset = _timedelta_microseconds(observation_time - start_time)
    span = _timedelta_microseconds(end_time - start_time)
    return float(Decimal(offset) / Decimal(span))


def _kp_coordinate(kp: float, scale_min: float, scale_max: float) -> float:
    value = Decimal.from_float(kp)
    lower = Decimal.from_float(scale_min)
    upper = Decimal.from_float(scale_max)
    return float((value - lower) / (upper - lower))


def build_history_visualization(
    records: Sequence[HistoricalKpRecord],
    *,
    preset: str = DEFAULT_HISTORY_PRESET,
    viewport_end_utc: datetime | None = None,
) -> HistoryVisualizationState:
    """Build deterministic viewport chart state without mutating journal input."""
    if preset != ALL_HISTORY_VIEW:
        _require_preset(preset)

    indexed_records = tuple(enumerate(records))
    if not indexed_records:
        if preset == ALL_HISTORY_VIEW or viewport_end_utc is None:
            resolved_viewport_start = None
            resolved_viewport_end = None
            empty_message = "No complete supported history records are available."
        else:
            resolved_viewport_end = viewport_end_utc
            resolved_viewport_start = viewport_start_for_end(
                resolved_viewport_end,
                preset,
            )
            empty_message = "No accepted history in this interval."

        return HistoryVisualizationState(
            points=(),
            segments=(),
            observation_start_utc=None,
            observation_end_utc=None,
            viewport_start_utc=resolved_viewport_start,
            viewport_end_utc=resolved_viewport_end,
            selected_preset=preset,
            kp_scale_min=0.0,
            kp_scale_max=9.0,
            is_empty=True,
            empty_message=empty_message,
        )

    chronological = tuple(
        sorted(
            indexed_records,
            key=lambda item: (item[1].observation_time_utc, item[0]),
        )
    )

    observation_start = chronological[0][1].observation_time_utc
    observation_end = chronological[-1][1].observation_time_utc

    if preset == ALL_HISTORY_VIEW:
        resolved_viewport_start = observation_start
        resolved_viewport_end = observation_end
    else:
        resolved_viewport_end = (
            observation_end
            if viewport_end_utc is None
            else viewport_end_utc
        )
        resolved_viewport_start = viewport_start_for_end(
            resolved_viewport_end,
            preset,
        )

    kp_scale_min = min(0.0, *(record.kp for _, record in chronological))
    kp_scale_max = max(9.0, *(record.kp for _, record in chronological))

    visible_records = tuple(
        (journal_index, record)
        for journal_index, record in chronological
        if (
            resolved_viewport_start
            <= record.observation_time_utc
            <= resolved_viewport_end
        )
    )

    if not visible_records:
        return HistoryVisualizationState(
            points=(),
            segments=(),
            observation_start_utc=observation_start,
            observation_end_utc=observation_end,
            viewport_start_utc=resolved_viewport_start,
            viewport_end_utc=resolved_viewport_end,
            selected_preset=preset,
            kp_scale_min=kp_scale_min,
            kp_scale_max=kp_scale_max,
            is_empty=True,
            empty_message="No accepted history in this interval.",
        )

    points = tuple(
        HistoryPlotPoint(
            original_journal_index=journal_index,
            observation_time_utc=record.observation_time_utc,
            period_hours=getattr(record, "period_hours", None),
            kp=record.kp,
            record_disposition=record.record_disposition,
            source_kind=record.source_kind,
            is_ordinary_observation=(
                record.record_disposition != AUTHORITY_REVISION
                and record.source_kind != "minute_only"
            ),
            is_authority_revision=(
                record.record_disposition == AUTHORITY_REVISION
            ),
            is_minute_only=record.source_kind == "minute_only",
            marker_shape=(
                MARKER_DIAMOND
                if record.record_disposition == AUTHORITY_REVISION
                else MARKER_CIRCLE
            ),
            marker_fill=(
                MARKER_OUTLINE
                if record.source_kind == "minute_only"
                else MARKER_SOLID
            ),
            normalized_x=_time_coordinate(
                record.observation_time_utc,
                resolved_viewport_start,
                resolved_viewport_end,
            ),
            normalized_y=_kp_coordinate(
                record.kp,
                kp_scale_min,
                kp_scale_max,
            ),
        )
        for journal_index, record in visible_records
    )

    points_by_time: dict[datetime, list[HistoryPlotPoint]] = {}
    for point in points:
        points_by_time.setdefault(
            point.observation_time_utc,
            [],
        ).append(point)

    segments: list[HistoryPlotSegment] = []

    # Preserve deterministic same-timestamp factual progression without
    # treating it as elapsed coverage.
    for timestamp in sorted(points_by_time):
        group = points_by_time[timestamp]
        for index in range(len(group) - 1):
            segments.append(
                HistoryPlotSegment(
                    start=group[index],
                    end=group[index + 1],
                )
            )

    # Three-hour continuity is resolved only from unique accepted
    # three-hour observation periods. Minute-only facts and raw row
    # multiplicity cannot bridge a missing three-hour period.
    three_hour_groups: list[
        tuple[datetime, list[HistoryPlotPoint]]
    ] = []

    for timestamp in sorted(points_by_time):
        group = [
            point
            for point in points_by_time[timestamp]
            if point.period_hours == 3 and not point.is_minute_only
        ]
        if group:
            three_hour_groups.append((timestamp, group))

    for index in range(len(three_hour_groups) - 1):
        start_time, start_group = three_hour_groups[index]
        end_time, end_group = three_hour_groups[index + 1]

        if end_time - start_time != timedelta(hours=3):
            continue

        segments.append(
            HistoryPlotSegment(
                start=start_group[-1],
                end=end_group[0],
            )
        )

    return HistoryVisualizationState(
        points=points,
        segments=tuple(segments),
        observation_start_utc=observation_start,
        observation_end_utc=observation_end,
        viewport_start_utc=resolved_viewport_start,
        viewport_end_utc=resolved_viewport_end,
        selected_preset=preset,
        kp_scale_min=kp_scale_min,
        kp_scale_max=kp_scale_max,
        is_empty=False,
        empty_message="",
    )
