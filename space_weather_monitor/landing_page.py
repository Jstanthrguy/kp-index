from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Iterable, Mapping

from .models import KpObservation, OfficialAlert, SpaceWeatherSnapshot
from .noaa_client import active_warning_max, forecast_max
from .presentation import classify_data_health, observation_is_stale
from .util import human_age, kp_class, kp_color_hex, kp_to_g_level


_AUTHORITY_LABELS = {
    "three_hour_current_estimated": "CURRENT 3-HOUR Kp ESTIMATE",
    "three_hour_current_observed": "CURRENT 3-HOUR OBSERVED Kp",
    "three_hour_observed": "LATEST OBSERVED PLANETARY Kp",
    "minute_only": "DEVELOPING 1-MINUTE Kp",
}


@dataclass(frozen=True)
class HeroState:
    available: bool
    value: float | None
    value_text: str
    authority_label: str
    source_kind: str | None
    source_label: str | None
    source_warning: str | None
    source_timestamp: datetime | None
    interval_start: datetime | None
    interval_end: datetime | None
    interval_text: str
    kp_class: int | None
    g_level: int | None
    g_label: str
    provisional: bool
    stale: bool
    drives_threshold_alerts: bool
    primary_color: str | None


@dataclass(frozen=True)
class OperationalHoldState:
    active: bool
    kp_class: int | None
    g_level: int | None
    g_label: str | None
    reason: str | None
    exceeds_hero_class: bool


@dataclass(frozen=True)
class DevelopingMinuteState:
    available: bool
    value: float | None
    value_text: str
    timestamp: datetime | None
    timestamp_text: str
    age: timedelta | None
    age_text: str
    source_label: str | None
    source_warning: str | None
    detail: str | None


@dataclass(frozen=True)
class CompletedObservationState:
    available: bool
    value: float | None
    value_text: str
    kp_class: int | None
    g_level: int | None
    g_label: str
    interval_start: datetime | None
    interval_end: datetime | None
    interval_text: str
    source_label: str | None
    detail: str | None


@dataclass(frozen=True)
class ActiveWarningState:
    available: bool
    product_id: str | None
    headline: str | None
    message: str | None
    threshold_kp: int | None
    noaa_scale: str | None
    issue_time: datetime | None
    validity_start: datetime | None
    validity_end: datetime | None
    issue_time_text: str
    validity_text: str
    detail: str | None


@dataclass(frozen=True)
class ForecastMaximumState:
    available: bool
    value: float | None
    value_text: str
    kp_class: int | None
    g_level: int | None
    g_label: str
    forecast_kind: str | None
    forecast_start: datetime | None
    forecast_end: datetime | None
    forecast_text: str
    detail: str | None


@dataclass(frozen=True)
class CurrentWatchState:
    available: bool
    product_id: str | None
    headline: str | None
    message: str | None
    noaa_scale: str | None
    issue_time: datetime | None
    validity_start: datetime | None
    validity_end: datetime | None
    issue_time_text: str
    validity_text: str
    detail: str | None


@dataclass(frozen=True)
class OutlookDayState:
    date_utc: date
    active_probability: int
    minor_storm_probability: int
    moderate_storm_probability: int
    strong_extreme_probability: int
    kp_ge_4_probability: int
    kp_ge_5_probability: int
    kp_ge_6_probability: int
    kp_ge_7_probability: int


@dataclass(frozen=True)
class OutlookState:
    available: bool
    issued_at: datetime | None
    issued_at_text: str
    source_url: str | None
    days: tuple[OutlookDayState, ...]
    detail: str | None


@dataclass(frozen=True)
class OfficialMessageState:
    available: bool
    product_id: str | None
    headline: str | None
    message: str | None
    noaa_scale: str | None
    threshold_kp: int | None
    issue_time: datetime | None
    issue_time_text: str
    detail: str | None


@dataclass(frozen=True)
class DataHealthState:
    code: str
    text: str
    tooltip: str | None
    output_failures: tuple[str, ...]


@dataclass(frozen=True)
class LandingPageState:
    hero: HeroState
    operational_hold: OperationalHoldState
    developing_minute: DevelopingMinuteState
    completed_observation: CompletedObservationState
    active_warning: ActiveWarningState
    forecast_maximum: ForecastMaximumState
    current_watch: CurrentWatchState
    outlook: OutlookState
    official_message: OfficialMessageState
    data_health: DataHealthState


def _format_value(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _timezone_label(value: datetime) -> str:
    return value.tzname() or value.strftime("UTC%z")


def _format_timestamp(value: datetime | None, local_tz: tzinfo) -> str:
    if value is None:
        return "Unavailable"
    local = value.astimezone(local_tz)
    return f"{local:%Y-%m-%d %H:%M} {_timezone_label(local)}"


def _format_interval(start: datetime | None, end: datetime | None, local_tz: tzinfo) -> str:
    if start is None:
        return "Unavailable"
    if end is None:
        return _format_timestamp(start, local_tz)
    start_local = start.astimezone(local_tz)
    end_local = end.astimezone(local_tz)
    if start_local.date() == end_local.date():
        return (
            f"{start_local:%Y-%m-%d %H:%M}–{end_local:%H:%M} "
            f"{_timezone_label(end_local)}"
        )
    return (
        f"{start_local:%Y-%m-%d %H:%M}–{end_local:%Y-%m-%d %H:%M} "
        f"{_timezone_label(end_local)}"
    )


def _format_validity(alert: OfficialAlert | None, local_tz: tzinfo) -> str:
    if alert is None:
        return "Unavailable"
    start = alert.valid_from_utc
    end = alert.valid_to_utc
    if start is not None and end is not None:
        return f"{_format_timestamp(start, local_tz)} – {_format_timestamp(end, local_tz)}"
    if start is not None:
        return f"From {_format_timestamp(start, local_tz)}"
    if end is not None:
        return f"Until {_format_timestamp(end, local_tz)}"
    return "Validity window not published"


def _hero_state(
    observation: KpObservation | None,
    config: Mapping[str, Any],
    now: datetime,
    local_tz: tzinfo,
) -> HeroState:
    if observation is None:
        return HeroState(
            available=False,
            value=None,
            value_text="—",
            authority_label="OPERATIONAL PLANETARY Kp",
            source_kind=None,
            source_label=None,
            source_warning=None,
            source_timestamp=None,
            interval_start=None,
            interval_end=None,
            interval_text="No usable operational Kp",
            kp_class=None,
            g_level=None,
            g_label="Unavailable",
            provisional=False,
            stale=False,
            drives_threshold_alerts=False,
            primary_color=None,
        )

    value = observation.estimated_kp
    category = kp_class(value)
    level, label = kp_to_g_level(value)
    return HeroState(
        available=True,
        value=value,
        value_text=_format_value(value),
        authority_label=_AUTHORITY_LABELS.get(
            observation.source_kind,
            "OPERATIONAL PLANETARY Kp",
        ),
        source_kind=observation.source_kind,
        source_label=observation.source_label,
        source_warning=observation.source_warning,
        source_timestamp=observation.time_utc,
        interval_start=observation.time_utc,
        interval_end=observation.period_end_utc,
        interval_text=_format_interval(
            observation.time_utc,
            observation.period_end_utc,
            local_tz,
        ),
        kp_class=category,
        g_level=level,
        g_label=label,
        provisional=observation.source_kind == "minute_only",
        stale=observation_is_stale(observation, config, now=now),
        drives_threshold_alerts=observation.drives_threshold_alerts,
        primary_color=kp_color_hex(value),
    )


def _hold_state(snapshot: SpaceWeatherSnapshot, hero: HeroState) -> OperationalHoldState:
    held_class = snapshot.hold_kp_class
    if held_class is None:
        return OperationalHoldState(False, None, None, None, snapshot.hold_reason, False)
    level, label = kp_to_g_level(float(held_class))
    return OperationalHoldState(
        active=True,
        kp_class=held_class,
        g_level=level,
        g_label=label,
        reason=snapshot.hold_reason,
        exceeds_hero_class=hero.kp_class is not None and held_class > hero.kp_class,
    )


def _developing_minute_state(
    snapshot: SpaceWeatherSnapshot,
    now: datetime,
    local_tz: tzinfo,
) -> DevelopingMinuteState:
    observation = snapshot.minute_kp
    detail = snapshot.errors.get("minute_kp")
    if observation is None:
        return DevelopingMinuteState(
            False,
            None,
            "—",
            None,
            "Unavailable",
            None,
            "Unavailable",
            None,
            None,
            detail,
        )
    age = now - observation.time_utc
    return DevelopingMinuteState(
        available=True,
        value=observation.estimated_kp,
        value_text=_format_value(observation.estimated_kp),
        timestamp=observation.time_utc,
        timestamp_text=_format_timestamp(observation.time_utc, local_tz),
        age=age,
        age_text=f"{human_age(age.total_seconds())} old",
        source_label=observation.source_label,
        source_warning=observation.source_warning,
        detail=detail,
    )


def _completed_observation_state(
    snapshot: SpaceWeatherSnapshot,
    local_tz: tzinfo,
) -> CompletedObservationState:
    observation = snapshot.observed_kp
    detail = snapshot.errors.get("observed_kp")
    if observation is None:
        return CompletedObservationState(
            False,
            None,
            "—",
            None,
            None,
            "Unavailable",
            None,
            None,
            "Unavailable",
            None,
            detail,
        )
    category = kp_class(observation.estimated_kp)
    level, label = kp_to_g_level(observation.estimated_kp)
    return CompletedObservationState(
        available=True,
        value=observation.estimated_kp,
        value_text=_format_value(observation.estimated_kp),
        kp_class=category,
        g_level=level,
        g_label=label,
        interval_start=observation.time_utc,
        interval_end=observation.period_end_utc,
        interval_text=_format_interval(
            observation.time_utc,
            observation.period_end_utc,
            local_tz,
        ),
        source_label=observation.source_label,
        detail=detail,
    )


def _active_warning_state(
    snapshot: SpaceWeatherSnapshot,
    now: datetime,
    local_tz: tzinfo,
) -> ActiveWarningState:
    warning = active_warning_max(snapshot.alerts, now=now)
    detail = snapshot.errors.get("alerts")
    if warning is None:
        return ActiveWarningState(
            False,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            "Unavailable",
            "Unavailable",
            detail,
        )
    return ActiveWarningState(
        available=True,
        product_id=warning.product_id,
        headline=warning.headline,
        message=warning.message,
        threshold_kp=warning.threshold_kp,
        noaa_scale=warning.noaa_scale,
        issue_time=warning.issue_time_utc,
        validity_start=warning.valid_from_utc,
        validity_end=warning.valid_to_utc,
        issue_time_text=_format_timestamp(warning.issue_time_utc, local_tz),
        validity_text=_format_validity(warning, local_tz),
        detail=detail,
    )


def _forecast_maximum_state(
    snapshot: SpaceWeatherSnapshot,
    now: datetime,
    local_tz: tzinfo,
) -> ForecastMaximumState:
    maximum = forecast_max(snapshot.forecast, now=now, hours=24)
    detail = snapshot.errors.get("forecast")
    if maximum is None:
        return ForecastMaximumState(
            False,
            None,
            "—",
            None,
            None,
            "Unavailable",
            None,
            None,
            None,
            "Unavailable",
            detail,
        )
    category = kp_class(maximum.kp)
    level, label = kp_to_g_level(maximum.kp)
    return ForecastMaximumState(
        available=True,
        value=maximum.kp,
        value_text=_format_value(maximum.kp),
        kp_class=category,
        g_level=level,
        g_label=label,
        forecast_kind=maximum.kind,
        forecast_start=maximum.time_utc,
        forecast_end=maximum.period_end_utc,
        forecast_text=_format_interval(
            maximum.time_utc,
            maximum.period_end_utc,
            local_tz,
        ),
        detail=detail,
    )


def _watch_qualifies(alert: OfficialAlert, now: datetime) -> bool:
    if not alert.is_watch:
        return False
    if alert.valid_to_utc is not None and now > alert.valid_to_utc:
        return False
    if alert.valid_to_utc is None and now > alert.issue_time_utc + timedelta(days=3):
        return False
    if alert.valid_from_utc is not None and now < alert.valid_from_utc:
        return True
    if alert.valid_to_utc is not None:
        return now <= alert.valid_to_utc
    return now <= alert.issue_time_utc + timedelta(days=3)


def _current_watch_state(
    snapshot: SpaceWeatherSnapshot,
    now: datetime,
    local_tz: tzinfo,
) -> CurrentWatchState:
    candidates = [alert for alert in snapshot.alerts if _watch_qualifies(alert, now)]
    watch = max(
        candidates,
        key=lambda alert: (
            alert.issue_time_utc,
            alert.product_id,
            alert.headline,
            alert.message,
        ),
        default=None,
    )
    detail = snapshot.errors.get("alerts")
    if watch is None:
        return CurrentWatchState(
            False,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            "Unavailable",
            "Unavailable",
            detail,
        )
    return CurrentWatchState(
        available=True,
        product_id=watch.product_id,
        headline=watch.headline,
        message=watch.message,
        noaa_scale=watch.noaa_scale,
        issue_time=watch.issue_time_utc,
        validity_start=watch.valid_from_utc,
        validity_end=watch.valid_to_utc,
        issue_time_text=_format_timestamp(watch.issue_time_utc, local_tz),
        validity_text=_format_validity(watch, local_tz),
        detail=detail,
    )


def _outlook_state(snapshot: SpaceWeatherSnapshot, local_tz: tzinfo) -> OutlookState:
    outlook = snapshot.outlook
    detail = snapshot.errors.get("outlook")
    if outlook is None:
        return OutlookState(False, None, "Unavailable", None, (), detail)
    days: list[OutlookDayState] = []
    for day in outlook.days:
        cumulative = day.cumulative_threshold_probabilities
        days.append(
            OutlookDayState(
                date_utc=day.date_utc,
                active_probability=day.active_probability,
                minor_storm_probability=day.minor_storm_probability,
                moderate_storm_probability=day.moderate_storm_probability,
                strong_extreme_probability=day.strong_extreme_probability,
                kp_ge_4_probability=cumulative[4],
                kp_ge_5_probability=cumulative[5],
                kp_ge_6_probability=cumulative[6],
                kp_ge_7_probability=cumulative[7],
            )
        )
    return OutlookState(
        available=True,
        issued_at=outlook.issued_at_utc,
        issued_at_text=_format_timestamp(outlook.issued_at_utc, local_tz),
        source_url=outlook.source_url,
        days=tuple(days),
        detail=detail,
    )


def _official_message_state(
    snapshot: SpaceWeatherSnapshot,
    local_tz: tzinfo,
) -> OfficialMessageState:
    latest = max(
        snapshot.alerts,
        key=lambda alert: (
            alert.issue_time_utc,
            alert.product_id,
            alert.headline,
            alert.message,
        ),
        default=None,
    )
    detail = snapshot.errors.get("alerts")
    if latest is None:
        return OfficialMessageState(
            False,
            None,
            None,
            None,
            None,
            None,
            None,
            "Unavailable",
            detail,
        )
    return OfficialMessageState(
        available=True,
        product_id=latest.product_id,
        headline=latest.headline,
        message=latest.message,
        noaa_scale=latest.noaa_scale,
        threshold_kp=latest.threshold_kp,
        issue_time=latest.issue_time_utc,
        issue_time_text=_format_timestamp(latest.issue_time_utc, local_tz),
        detail=detail,
    )


def build_landing_page_state(
    snapshot: SpaceWeatherSnapshot,
    config: Mapping[str, Any],
    *,
    last_check_completed_at_utc: datetime,
    now: datetime,
    local_tz: tzinfo | None = None,
    output_failures: Iterable[str] = (),
) -> LandingPageState:
    """Resolve immutable landing-page presentation state without side effects."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if (
        last_check_completed_at_utc.tzinfo is None
        or last_check_completed_at_utc.utcoffset() is None
    ):
        raise ValueError("last_check_completed_at_utc must be timezone-aware")
    display_tz = local_tz or now.tzinfo
    failures = tuple(output_failures)

    hero = _hero_state(snapshot.kp, config, now, display_tz)
    health = classify_data_health(
        snapshot,
        config,
        last_check_completed_at_utc=last_check_completed_at_utc,
        now=now,
        output_failures=failures,
    )
    return LandingPageState(
        hero=hero,
        operational_hold=_hold_state(snapshot, hero),
        developing_minute=_developing_minute_state(snapshot, now, display_tz),
        completed_observation=_completed_observation_state(snapshot, display_tz),
        active_warning=_active_warning_state(snapshot, now, display_tz),
        forecast_maximum=_forecast_maximum_state(snapshot, now, display_tz),
        current_watch=_current_watch_state(snapshot, now, display_tz),
        outlook=_outlook_state(snapshot, display_tz),
        official_message=_official_message_state(snapshot, display_tz),
        data_health=DataHealthState(
            code=health.code,
            text=health.text,
            tooltip=health.tooltip,
            output_failures=tuple(sorted(set(failures))),
        ),
    )
