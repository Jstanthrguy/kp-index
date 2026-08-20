from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Sequence

from .history_reader import AUTHORITY_REVISION, HistoricalKpRecord


MARKER_CIRCLE = "circle"
MARKER_DIAMOND = "diamond"
MARKER_SOLID = "solid"
MARKER_OUTLINE = "outline"


@dataclass(frozen=True)
class HistoryPlotPoint:
    """One persisted historical fact positioned for chronological display."""

    original_journal_index: int
    observation_time_utc: datetime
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
    kp_scale_min: float
    kp_scale_max: float
    is_empty: bool
    empty_message: str
    x_axis_authority: str = "observation_time_utc"
    y_axis_authority: str = "kp"
    connection_meaning: str = "consecutive stored historical points"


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
) -> HistoryVisualizationState:
    """Build chronological chart state without mutating journal-order input."""
    indexed_records = tuple(enumerate(records))
    if not indexed_records:
        return HistoryVisualizationState(
            points=(),
            segments=(),
            observation_start_utc=None,
            observation_end_utc=None,
            kp_scale_min=0.0,
            kp_scale_max=9.0,
            is_empty=True,
            empty_message="No complete supported history records are available.",
        )

    chronological = tuple(
        sorted(
            indexed_records,
            key=lambda item: (item[1].observation_time_utc, item[0]),
        )
    )
    observation_start = chronological[0][1].observation_time_utc
    observation_end = chronological[-1][1].observation_time_utc
    kp_scale_min = min(0.0, *(record.kp for _, record in chronological))
    kp_scale_max = max(9.0, *(record.kp for _, record in chronological))

    points = tuple(
        HistoryPlotPoint(
            original_journal_index=journal_index,
            observation_time_utc=record.observation_time_utc,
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
                observation_start,
                observation_end,
            ),
            normalized_y=_kp_coordinate(
                record.kp,
                kp_scale_min,
                kp_scale_max,
            ),
        )
        for journal_index, record in chronological
    )
    segments = tuple(
        HistoryPlotSegment(start=points[index], end=points[index + 1])
        for index in range(len(points) - 1)
    )

    return HistoryVisualizationState(
        points=points,
        segments=segments,
        observation_start_utc=observation_start,
        observation_end_utc=observation_end,
        kp_scale_min=kp_scale_min,
        kp_scale_max=kp_scale_max,
        is_empty=False,
        empty_message="",
    )
