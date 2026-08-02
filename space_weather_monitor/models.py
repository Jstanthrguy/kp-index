from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class KpObservation:
    time_utc: datetime
    estimated_kp: float
    kp_code: str
    integer_kp: int
    source_kind: str = "minute_estimate"
    source_label: str = "NOAA one-minute estimate"
    source_url: str = ""
    source_warning: str | None = None
    period_hours: int | None = None

    @property
    def is_fallback(self) -> bool:
        return self.source_kind in {"three_hour_observed", "minute_only"}

    @property
    def period_end_utc(self) -> datetime | None:
        if self.period_hours is None:
            return None
        return self.time_utc + timedelta(hours=self.period_hours)

    @property
    def drives_threshold_alerts(self) -> bool:
        return self.source_kind in {
            "three_hour_current_estimated",
            "three_hour_current_observed",
            "three_hour_observed",
        }


@dataclass(frozen=True)
class ForecastPoint:
    time_utc: datetime
    kp: float
    kind: str
    noaa_scale: str | None = None

    @property
    def period_end_utc(self) -> datetime:
        return self.time_utc + timedelta(hours=3)


@dataclass(frozen=True)
class GeomagneticOutlookDay:
    date_utc: date
    active_probability: int
    minor_storm_probability: int
    moderate_storm_probability: int
    strong_extreme_probability: int

    @property
    def cumulative_threshold_probabilities(self) -> dict[int, int]:
        """Return NOAA category probabilities as cumulative Kp thresholds.

        NOAA's categories are mutually exclusive: Active (Kp 4), Minor (Kp 5),
        Moderate (Kp 6), and Strong-Extreme (Kp 7-9). Cumulative thresholds
        mirror the presentation commonly used by aviation apps without changing
        the underlying NOAA probabilities.
        """
        return {
            4: min(
                100,
                self.active_probability
                + self.minor_storm_probability
                + self.moderate_storm_probability
                + self.strong_extreme_probability,
            ),
            5: min(
                100,
                self.minor_storm_probability
                + self.moderate_storm_probability
                + self.strong_extreme_probability,
            ),
            6: min(100, self.moderate_storm_probability + self.strong_extreme_probability),
            7: min(100, self.strong_extreme_probability),
        }


@dataclass(frozen=True)
class GeomagneticOutlook:
    issued_at_utc: datetime
    days: list[GeomagneticOutlookDay]
    source_url: str


@dataclass(frozen=True)
class OfficialAlert:
    product_id: str
    issue_time_utc: datetime
    headline: str
    message: str
    noaa_scale: str | None = None
    threshold_kp: int | None = None
    valid_from_utc: datetime | None = None
    valid_to_utc: datetime | None = None

    @property
    def key(self) -> str:
        return f"{self.product_id}|{self.issue_time_utc.isoformat()}"

    @property
    def is_warning(self) -> bool:
        upper = self.headline.upper()
        return upper.startswith("WARNING:") or upper.startswith("EXTENDED WARNING:")

    @property
    def is_watch(self) -> bool:
        return self.headline.upper().startswith("WATCH:")

    def is_active(self, now: datetime) -> bool:
        if not self.is_warning or self.valid_to_utc is None:
            return False
        if self.valid_from_utc is not None and now < self.valid_from_utc:
            return False
        return now <= self.valid_to_utc


@dataclass
class SpaceWeatherSnapshot:
    fetched_at_utc: datetime
    kp: KpObservation | None = None
    minute_kp: KpObservation | None = None
    observed_kp: KpObservation | None = None
    hold_kp_class: int | None = None
    hold_reason: str | None = None
    forecast: list[ForecastPoint] = field(default_factory=list)
    outlook: GeomagneticOutlook | None = None
    alerts: list[OfficialAlert] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AlertEvent:
    kind: str
    title: str
    body: str
    urgency: str = "normal"
    allow_notification: bool = True
    allow_speech: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
