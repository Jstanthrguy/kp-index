from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


UTC = timezone.utc

SCHEMA_ID = "kp_index.kp_history_record"
SCHEMA_VERSION = 1

NEW_EFFECTIVE_OBSERVATION = "NEW_EFFECTIVE_OBSERVATION"
AUTHORITY_REVISION = "AUTHORITY_REVISION"

_RECORD_DISPOSITIONS = frozenset(
    (
        NEW_EFFECTIVE_OBSERVATION,
        AUTHORITY_REVISION,
    )
)

_REQUIRED_FIELDS = frozenset(
    (
        "schema_id",
        "schema_version",
        "record_disposition",
        "check_completed_at_utc",
        "snapshot_fetched_at_utc",
        "observation_time_utc",
        "period_hours",
        "period_end_utc",
        "kp",
        "kp_class",
        "g_level",
        "g_label",
        "source_kind",
        "source_label",
        "source_url",
        "drives_threshold_alerts",
    )
)


@dataclass(frozen=True)
class HistoricalKpRecord:
    """One factual authority state preserved from the persisted journal."""

    schema_id: str
    schema_version: int
    record_disposition: str
    check_completed_at_utc: datetime
    snapshot_fetched_at_utc: datetime
    observation_time_utc: datetime
    period_hours: int | None
    period_end_utc: datetime | None
    kp: float
    kp_class: int
    g_level: int
    g_label: str
    source_kind: str
    source_label: str
    source_url: str
    drives_threshold_alerts: bool


@dataclass(frozen=True)
class HistoryReadResult:
    """Immutable records and nonfatal integrity information from one scan."""

    path: Path
    records: tuple[HistoricalKpRecord, ...]
    malformed_record_count: int = 0
    unsupported_record_count: int = 0
    incomplete_final_line_count: int = 0
    read_error: str | None = None


def default_history_path() -> Path:
    """Return the canonical journal path without creating any directories."""
    configured_root = os.environ.get("XDG_STATE_HOME")
    if configured_root:
        state_root = Path(configured_root).expanduser()
    else:
        state_root = Path.home() / ".local" / "state"
    return state_root / "space-weather-monitor" / "kp_history.jsonl"


def _utc_datetime(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp is not text")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("timestamp is not ISO-8601") from exc
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("timestamp is not UTC-aware")
    return parsed.astimezone(UTC)


def _strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        numeric_value = float(value)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(numeric_value)


def _decode_record(payload: Any) -> HistoricalKpRecord:
    if not isinstance(payload, dict):
        raise ValueError("record is not an object")
    if not _REQUIRED_FIELDS.issubset(payload):
        raise ValueError("record is missing required fields")
    if payload["record_disposition"] not in _RECORD_DISPOSITIONS:
        raise ValueError("record disposition is not recognized")

    check_completed = _utc_datetime(payload["check_completed_at_utc"])
    snapshot_fetched = _utc_datetime(payload["snapshot_fetched_at_utc"])
    observation_time = _utc_datetime(payload["observation_time_utc"])

    raw_period_end = payload["period_end_utc"]
    period_end = None if raw_period_end is None else _utc_datetime(raw_period_end)

    period_hours = payload["period_hours"]
    if period_hours is not None and not _strict_int(period_hours):
        raise ValueError("period_hours is not an integer or null")
    if not _finite_number(payload["kp"]):
        raise ValueError("kp is not a finite number")
    if not _strict_int(payload["kp_class"]):
        raise ValueError("kp_class is not an integer")
    if not _strict_int(payload["g_level"]):
        raise ValueError("g_level is not an integer")

    for field in ("g_label", "source_kind", "source_label", "source_url"):
        if not isinstance(payload[field], str):
            raise ValueError(f"{field} is not text")
    if not isinstance(payload["drives_threshold_alerts"], bool):
        raise ValueError("drives_threshold_alerts is not boolean")

    if payload["source_kind"] == "minute_only" and (
        period_hours is not None
        or period_end is not None
        or payload["drives_threshold_alerts"] is not False
    ):
        raise ValueError("minute_only record has inconsistent provisional fields")

    return HistoricalKpRecord(
        schema_id=payload["schema_id"],
        schema_version=payload["schema_version"],
        record_disposition=payload["record_disposition"],
        check_completed_at_utc=check_completed,
        snapshot_fetched_at_utc=snapshot_fetched,
        observation_time_utc=observation_time,
        period_hours=period_hours,
        period_end_utc=period_end,
        kp=float(payload["kp"]),
        kp_class=payload["kp_class"],
        g_level=payload["g_level"],
        g_label=payload["g_label"],
        source_kind=payload["source_kind"],
        source_label=payload["source_label"],
        source_url=payload["source_url"],
        drives_threshold_alerts=payload["drives_threshold_alerts"],
    )


def read_history(path: str | Path | None = None) -> HistoryReadResult:
    """Read complete valid JSONL records without modifying the journal."""
    selected_path = (
        default_history_path()
        if path is None
        else Path(path).expanduser()
    )

    try:
        journal_bytes = selected_path.read_bytes()
    except FileNotFoundError:
        return HistoryReadResult(path=selected_path, records=())
    except OSError as exc:
        return HistoryReadResult(
            path=selected_path,
            records=(),
            read_error=str(exc),
        )

    records: list[HistoricalKpRecord] = []
    malformed_count = 0
    unsupported_count = 0
    incomplete_count = 0

    for raw_line in journal_bytes.splitlines(keepends=True):
        if not raw_line.endswith(b"\n"):
            incomplete_count += 1
            continue

        encoded_record = raw_line[:-1]
        if encoded_record.endswith(b"\r"):
            encoded_record = encoded_record[:-1]

        try:
            payload = json.loads(encoded_record.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            malformed_count += 1
            continue

        if not isinstance(payload, dict):
            malformed_count += 1
            continue
        if "schema_id" not in payload or "schema_version" not in payload:
            malformed_count += 1
            continue
        if (
            payload["schema_id"] != SCHEMA_ID
            or not _strict_int(payload["schema_version"])
            or payload["schema_version"] != SCHEMA_VERSION
        ):
            unsupported_count += 1
            continue

        try:
            record = _decode_record(payload)
        except (TypeError, ValueError):
            malformed_count += 1
            continue
        records.append(record)

    return HistoryReadResult(
        path=selected_path,
        records=tuple(records),
        malformed_record_count=malformed_count,
        unsupported_record_count=unsupported_count,
        incomplete_final_line_count=incomplete_count,
    )
