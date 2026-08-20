from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import state_path
from .models import SpaceWeatherSnapshot
from .util import kp_class, kp_to_g_level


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


def history_path() -> Path:
    """Return the canonical v0.1 Kp history journal path."""
    return state_path().with_name("kp_history.jsonl")


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("history timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def _is_utc_timestamp(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return False
    offset = parsed.utcoffset()
    return offset is not None and offset == timedelta(0)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _decode_complete_record(raw_line: bytes) -> dict[str, Any] | None:
    raw_line = raw_line.strip()
    if not raw_line:
        return None

    try:
        payload = json.loads(raw_line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(payload, dict):
        return None
    if not _REQUIRED_FIELDS.issubset(payload):
        return None
    if payload.get("schema_id") != SCHEMA_ID:
        return None
    if payload.get("schema_version") != SCHEMA_VERSION:
        return None
    if payload.get("record_disposition") not in _RECORD_DISPOSITIONS:
        return None

    for key in (
        "check_completed_at_utc",
        "snapshot_fetched_at_utc",
        "observation_time_utc",
    ):
        if not _is_utc_timestamp(payload.get(key)):
            return None

    period_end = payload.get("period_end_utc")
    if period_end is not None and not _is_utc_timestamp(period_end):
        return None

    period_hours = payload.get("period_hours")
    if period_hours is not None and not _is_int(period_hours):
        return None

    if not _is_number(payload.get("kp")):
        return None
    if not _is_int(payload.get("kp_class")):
        return None
    if not _is_int(payload.get("g_level")):
        return None
    if not isinstance(payload.get("g_label"), str):
        return None
    if not isinstance(payload.get("source_kind"), str):
        return None
    if not isinstance(payload.get("source_label"), str):
        return None
    if not isinstance(payload.get("source_url"), str):
        return None
    if not isinstance(payload.get("drives_threshold_alerts"), bool):
        return None

    return payload


def _effective_period_key(record: dict[str, Any]) -> tuple[str, int | None]:
    return (
        str(record["observation_time_utc"]),
        record["period_hours"],
    )


def _authority_state_fingerprint(
    record: dict[str, Any],
) -> tuple[str, int | None, float, str]:
    return (
        str(record["observation_time_utc"]),
        record["period_hours"],
        float(record["kp"]),
        str(record["source_kind"]),
    )


def _last_complete_valid_record(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None

    last: dict[str, Any] | None = None

    with path.open("rb") as handle:
        for raw_line in handle:
            candidate = _decode_complete_record(raw_line)
            if candidate is not None:
                last = candidate

    return last


def _build_record(
    snapshot: SpaceWeatherSnapshot,
    check_completed_at_utc: datetime,
    disposition: str,
) -> dict[str, Any]:
    observation = snapshot.kp
    if observation is None:
        raise ValueError("cannot build history record without snapshot.kp")

    category = kp_class(observation.estimated_kp)
    g_level, g_label = kp_to_g_level(observation.estimated_kp)

    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "record_disposition": disposition,
        "check_completed_at_utc": _utc_iso(check_completed_at_utc),
        "snapshot_fetched_at_utc": _utc_iso(snapshot.fetched_at_utc),
        "observation_time_utc": _utc_iso(observation.time_utc),
        "period_hours": observation.period_hours,
        "period_end_utc": (
            _utc_iso(observation.period_end_utc)
            if observation.period_end_utc is not None
            else None
        ),
        "kp": float(observation.estimated_kp),
        "kp_class": category,
        "g_level": g_level,
        "g_label": g_label,
        "source_kind": observation.source_kind,
        "source_label": observation.source_label,
        "source_url": observation.source_url,
        "drives_threshold_alerts": observation.drives_threshold_alerts,
    }


class KpHistoryJournal:
    """Append-only factual history of accepted Kp Index authority states."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else history_path()
        self._last_record_loaded = False
        self._last_record: dict[str, Any] | None = None

    def _previous_record(self) -> dict[str, Any] | None:
        if not self._last_record_loaded:
            previous = _last_complete_valid_record(self.path)
            self._last_record = previous
            self._last_record_loaded = True
        return self._last_record

    def append_snapshot(
        self,
        snapshot: SpaceWeatherSnapshot,
        check_completed_at_utc: datetime,
    ) -> bool:
        observation = snapshot.kp
        if observation is None:
            return False

        observation_time = _utc_iso(observation.time_utc)

        current_period_key = (
            observation_time,
            observation.period_hours,
        )
        current_fingerprint = (
            observation_time,
            observation.period_hours,
            float(observation.estimated_kp),
            observation.source_kind,
        )

        previous = self._previous_record()

        if previous is not None:
            previous_fingerprint = _authority_state_fingerprint(previous)
            if current_fingerprint == previous_fingerprint:
                return False

            if current_period_key == _effective_period_key(previous):
                disposition = AUTHORITY_REVISION
            else:
                disposition = NEW_EFFECTIVE_OBSERVATION
        else:
            disposition = NEW_EFFECTIVE_OBSERVATION

        record = _build_record(
            snapshot,
            check_completed_at_utc,
            disposition,
        )
        try:
            self._append_record(record)
        except Exception:
            # A failed append has uncertain persistence state: some or all of
            # the record may already have reached disk. Force the next attempt
            # to rescan canonical persisted history before deduplicating.
            self._last_record = None
            self._last_record_loaded = False
            raise

        self._last_record = record
        self._last_record_loaded = True
        return True

    def _append_record(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

        needs_separator = False

        if self.path.exists():
            with self.path.open("rb") as existing:
                existing.seek(0, 2)
                size = existing.tell()
                if size:
                    existing.seek(-1, 2)
                    needs_separator = existing.read(1) != b"\n"

        encoded = (
            json.dumps(
                record,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            + b"\n"
        )

        with self.path.open("ab") as handle:
            if needs_separator:
                handle.write(b"\n")
            handle.write(encoded)
