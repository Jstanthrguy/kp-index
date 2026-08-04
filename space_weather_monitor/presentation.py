from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Iterable

from .models import KpObservation, SpaceWeatherSnapshot
from .util import human_age, utc_now


@dataclass(frozen=True)
class DataHealth:
    code: str
    text: str
    tooltip: str | None


def observation_is_stale(observation: KpObservation, config: dict[str, Any], now: datetime | None = None) -> bool:
    now = now or utc_now()
    if observation.source_kind == "minute_only":
        age_seconds = (now - observation.time_utc).total_seconds()
        return age_seconds > int(config["stale_after_minutes"]) * 60
    period_end = observation.period_end_utc or observation.time_utc
    if observation.source_kind.startswith("three_hour_current"):
        return now > period_end + timedelta(minutes=int(config["stale_after_minutes"]))
    return (now - period_end).total_seconds() > int(config["fallback_stale_after_minutes"]) * 60


def classify_data_health(
    snapshot: SpaceWeatherSnapshot,
    config: dict[str, Any],
    *,
    last_check_completed_at_utc: datetime,
    now: datetime,
    output_failures: Iterable[str] = (),
) -> DataHealth:
    """Classify source health without mixing it with refresh activity."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if (
        last_check_completed_at_utc.tzinfo is None
        or last_check_completed_at_utc.utcoffset() is None
    ):
        raise ValueError("last_check_completed_at_utc must be timezone-aware")
    failures = tuple(output_failures)
    checked_age = human_age(
        (now - last_check_completed_at_utc).total_seconds()
    )

    detail_lines: list[str] = []
    detail_lines.extend(f"{name}: {error}" for name, error in sorted(snapshot.errors.items()))
    detail_lines.extend(f"{name}: {warning}" for name, warning in sorted(snapshot.warnings.items()))
    detail_lines.extend(f"output: {failure}" for failure in sorted(set(failures)))
    tooltip = "\n".join(detail_lines) if detail_lines else None

    if snapshot.kp is None:
        return DataHealth("OFFLINE", f"OFFLINE · checked {checked_age} ago", tooltip)

    if observation_is_stale(snapshot.kp, config, now):
        return DataHealth("STALE", f"STALE · checked {checked_age} ago", tooltip)

    unavailable_count = len(snapshot.errors)
    if snapshot.kp.source_kind == "minute_only":
        suffix = f" · {unavailable_count} source{'s' if unavailable_count != 1 else ''} unavailable" if unavailable_count else ""
        return DataHealth("DEGRADED", f"DEGRADED · provisional Kp only{suffix} · checked {checked_age} ago", tooltip)

    if unavailable_count:
        suffix = f"{unavailable_count} source{'s' if unavailable_count != 1 else ''} unavailable"
        return DataHealth("PARTIAL", f"PARTIAL · {suffix} · checked {checked_age} ago", tooltip)

    if snapshot.warnings or failures:
        return DataHealth("DEGRADED", f"DEGRADED · checked {checked_age} ago", tooltip)

    return DataHealth("CURRENT", f"CURRENT · checked {checked_age} ago", tooltip)
