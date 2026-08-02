from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any, Callable

from .models import (
    ForecastPoint,
    GeomagneticOutlook,
    GeomagneticOutlookDay,
    KpObservation,
    OfficialAlert,
    SpaceWeatherSnapshot,
)
from .util import kp_class, parse_noaa_datetime, parse_noaa_message_datetime, utc_now

KP_URL = "https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"
KP_FALLBACK_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
FORECAST_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"
ALERTS_URL = "https://services.swpc.noaa.gov/products/alerts.json"
GEOMAG_OUTLOOK_URL = "https://services.swpc.noaa.gov/text/3-day-geomag-forecast.txt"

_RELEVANT_PRODUCT_IDS = {"MSIS", "SGIW"}
_HEADLINE_PREFIXES = ("ALERT:", "WARNING:", "EXTENDED WARNING:", "WATCH:", "SUMMARY:")


class NoaaDataError(RuntimeError):
    pass


class NoaaClient:
    def __init__(self, timeout_seconds: int = 12, retry_count: int = 1) -> None:
        self.timeout_seconds = timeout_seconds
        self.retry_count = max(0, int(retry_count))
        self._ssl_context = ssl.create_default_context()

    def _fetch_json(self, url: str, max_bytes: int = 2_000_000) -> Any:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "SpaceWeatherMonitor/0.1.6 (+local desktop utility)",
                "Accept": "application/json, text/plain;q=0.8, */*;q=0.1",
                "Cache-Control": "no-cache",
            },
        )
        last_error: BaseException | None = None
        for attempt in range(self.retry_count + 1):
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.timeout_seconds,
                    context=self._ssl_context,
                ) as response:
                    content_type = response.headers.get_content_type()
                    if not (
                        content_type in {"application/json", "text/json", "text/plain", "application/octet-stream"}
                        or content_type.endswith("+json")
                    ):
                        raise NoaaDataError(f"Unexpected content type {content_type!r} from {url}")
                    payload = response.read(max_bytes + 1)
                    if len(payload) > max_bytes:
                        raise NoaaDataError(f"Response exceeded {max_bytes} bytes from {url}")
                try:
                    return json.loads(payload.decode("utf-8-sig"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise NoaaDataError(f"Invalid JSON from {url}: {exc}") from exc
            except urllib.error.HTTPError as exc:
                last_error = exc
                detail = f"HTTP {exc.code} {exc.reason}"
                if 400 <= exc.code < 500 and exc.code != 429:
                    raise NoaaDataError(f"{detail} from {url}") from exc
            except (urllib.error.URLError, TimeoutError, OSError, NoaaDataError) as exc:
                last_error = exc
            if attempt < self.retry_count:
                time.sleep(0.5 * (attempt + 1))
        reason = getattr(last_error, "reason", last_error)
        raise NoaaDataError(f"{type(last_error).__name__}: {reason} ({url})") from last_error


    def _fetch_text(self, url: str, max_bytes: int = 500_000) -> str:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "SpaceWeatherMonitor/0.1.6 (+local desktop utility)",
                "Accept": "text/plain, */*;q=0.1",
                "Cache-Control": "no-cache",
            },
        )
        last_error: BaseException | None = None
        for attempt in range(self.retry_count + 1):
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.timeout_seconds,
                    context=self._ssl_context,
                ) as response:
                    payload = response.read(max_bytes + 1)
                    if len(payload) > max_bytes:
                        raise NoaaDataError(f"Response exceeded {max_bytes} bytes from {url}")
                try:
                    return payload.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise NoaaDataError(f"Invalid UTF-8 text from {url}: {exc}") from exc
            except urllib.error.HTTPError as exc:
                last_error = exc
                detail = f"HTTP {exc.code} {exc.reason}"
                if 400 <= exc.code < 500 and exc.code != 429:
                    raise NoaaDataError(f"{detail} from {url}") from exc
            except (urllib.error.URLError, TimeoutError, OSError, NoaaDataError) as exc:
                last_error = exc
            if attempt < self.retry_count:
                time.sleep(0.5 * (attempt + 1))
        reason = getattr(last_error, "reason", last_error)
        raise NoaaDataError(f"{type(last_error).__name__}: {reason} ({url})") from last_error

    def fetch_minute_kp(self) -> KpObservation:
        return self._parse_minute_kp(self._fetch_json(KP_URL))

    def fetch_observed_kp(self) -> KpObservation:
        return self._parse_three_hour_kp(self._fetch_json(KP_FALLBACK_URL))

    # Compatibility helper retained for callers outside the main snapshot path.
    def fetch_kp(self) -> KpObservation:
        try:
            return self.fetch_minute_kp()
        except NoaaDataError as primary_error:
            fallback = self.fetch_observed_kp()
            return KpObservation(
                time_utc=fallback.time_utc,
                estimated_kp=fallback.estimated_kp,
                kp_code=fallback.kp_code,
                integer_kp=fallback.integer_kp,
                source_kind=fallback.source_kind,
                source_label=fallback.source_label,
                source_url=fallback.source_url,
                source_warning=f"Minute Kp feed unavailable: {primary_error}",
                period_hours=fallback.period_hours,
            )

    @staticmethod
    def _parse_minute_kp(raw: Any) -> KpObservation:
        if not isinstance(raw, list) or not raw:
            raise NoaaDataError("Minute Kp feed was empty")
        candidates: list[KpObservation] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                candidates.append(
                    KpObservation(
                        time_utc=parse_noaa_datetime(str(item["time_tag"])),
                        estimated_kp=float(item["estimated_kp"]),
                        kp_code=str(item.get("kp", "")),
                        integer_kp=int(float(item.get("kp_index", item["estimated_kp"]))),
                        source_kind="minute_estimate",
                        source_label="NOAA developing one-minute estimated Kp",
                        source_url=KP_URL,
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        if not candidates:
            raise NoaaDataError("Minute Kp feed contained no valid records")
        return max(candidates, key=lambda item: item.time_utc)

    @staticmethod
    def _records_from_matrix_or_objects(raw: Any, feed_name: str) -> list[dict[str, Any]]:
        if isinstance(raw, list) and raw and isinstance(raw[0], dict):
            return [item for item in raw if isinstance(item, dict)]
        if isinstance(raw, list) and len(raw) > 1 and isinstance(raw[0], list):
            headers = [str(value).strip().lstrip("\ufeff") for value in raw[0]]
            records: list[dict[str, Any]] = []
            for row in raw[1:]:
                if isinstance(row, list) and len(row) >= len(headers):
                    records.append(dict(zip(headers, row)))
            return records
        raise NoaaDataError(f"{feed_name} had an unexpected structure")

    @classmethod
    def _parse_three_hour_kp(cls, raw: Any) -> KpObservation:
        records = cls._records_from_matrix_or_objects(raw, "Three-hour Kp feed")
        candidates: list[KpObservation] = []
        for item in records:
            try:
                kp = float(item.get("Kp", item.get("kp")))
                candidates.append(
                    KpObservation(
                        time_utc=parse_noaa_datetime(str(item["time_tag"])),
                        estimated_kp=kp,
                        kp_code=f"{kp:.2f}",
                        integer_kp=int(kp),
                        source_kind="three_hour_observed",
                        source_label="NOAA latest completed three-hour observed planetary Kp",
                        source_url=KP_FALLBACK_URL,
                        period_hours=3,
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        if not candidates:
            raise NoaaDataError("Three-hour Kp feed contained no valid records")
        return max(candidates, key=lambda item: item.time_utc)

    def fetch_forecast(self) -> list[ForecastPoint]:
        raw = self._fetch_json(FORECAST_URL)
        records = self._records_from_matrix_or_objects(raw, "Forecast feed")
        points: list[ForecastPoint] = []
        for item in records:
            normalized = {str(key).strip().lstrip("\ufeff").lower(): value for key, value in item.items()}
            try:
                raw_scale = normalized.get("noaa_scale")
                points.append(
                    ForecastPoint(
                        time_utc=parse_noaa_datetime(str(normalized["time_tag"])),
                        kp=float(normalized["kp"]),
                        kind=str(normalized["observed"]).strip().lower(),
                        noaa_scale=None if raw_scale in (None, "", "null") else str(raw_scale).strip(),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        if not points:
            raise NoaaDataError("Forecast feed contained no valid records")
        return sorted(points, key=lambda item: item.time_utc)


    def fetch_outlook(self) -> GeomagneticOutlook:
        return self._parse_geomagnetic_outlook(self._fetch_text(GEOMAG_OUTLOOK_URL))

    @staticmethod
    def _parse_geomagnetic_outlook(raw: str) -> GeomagneticOutlook:
        if not isinstance(raw, str) or not raw.strip():
            raise NoaaDataError("Three-day geomagnetic outlook was empty")

        issued_match = re.search(
            r"^:Issued:\s*(\d{4}\s+[A-Za-z]{3}\s+\d{2}\s+\d{4}\s+UTC)\s*$",
            raw,
            flags=re.MULTILINE,
        )
        range_match = re.search(
            r"^NOAA Geomagnetic Activity Probabilities\s+"
            r"(\d{2})\s+([A-Za-z]{3})-(\d{2})\s+([A-Za-z]{3})\s*$",
            raw,
            flags=re.MULTILINE,
        )
        if not issued_match or not range_match:
            raise NoaaDataError("Three-day geomagnetic outlook lacked issue or date metadata")
        try:
            issued = parse_noaa_message_datetime(issued_match.group(1))
            start_day = int(range_match.group(1))
            start_month = datetime.strptime(range_match.group(2), "%b").month
            end_month = datetime.strptime(range_match.group(4), "%b").month
        except ValueError as exc:
            raise NoaaDataError(f"Invalid outlook date metadata: {exc}") from exc

        categories = {
            "active": "active_probability",
            "minor storm": "minor_storm_probability",
            "moderate storm": "moderate_storm_probability",
            "strong-extreme storm": "strong_extreme_probability",
        }
        values: dict[str, list[int]] = {}
        for label, field_name in categories.items():
            match = re.search(
                rf"^{re.escape(label)}\s+([0-9/]+)\s*$",
                raw,
                flags=re.MULTILINE | re.IGNORECASE,
            )
            if not match:
                raise NoaaDataError(f"Three-day geomagnetic outlook lacked {label} probabilities")
            try:
                parsed = [int(value) for value in match.group(1).split("/")]
            except ValueError as exc:
                raise NoaaDataError(f"Invalid {label} probabilities") from exc
            if any(value < 0 or value > 100 for value in parsed):
                raise NoaaDataError(f"Out-of-range {label} probabilities")
            values[field_name] = parsed

        lengths = {len(item) for item in values.values()}
        if len(lengths) != 1 or not lengths or next(iter(lengths)) < 1:
            raise NoaaDataError("Three-day geomagnetic outlook probability columns were inconsistent")
        count = next(iter(lengths))

        start_year = issued.year
        if start_month < issued.month - 6:
            start_year += 1
        start = datetime(start_year, start_month, start_day, tzinfo=issued.tzinfo).date()
        # A month rollover is expected around the end of a month. Validate the
        # parsed range without requiring NOAA to keep exactly three columns.
        end_year = start_year + (1 if end_month < start_month else 0)
        try:
            advertised_end = datetime(end_year, end_month, int(range_match.group(3))).date()
        except ValueError as exc:
            raise NoaaDataError(f"Invalid outlook end date: {exc}") from exc
        calculated_end = start + timedelta(days=count - 1)
        if advertised_end != calculated_end:
            raise NoaaDataError("Three-day geomagnetic outlook date range did not match probability columns")

        days: list[GeomagneticOutlookDay] = []
        for index in range(count):
            days.append(
                GeomagneticOutlookDay(
                    date_utc=start + timedelta(days=index),
                    active_probability=values["active_probability"][index],
                    minor_storm_probability=values["minor_storm_probability"][index],
                    moderate_storm_probability=values["moderate_storm_probability"][index],
                    strong_extreme_probability=values["strong_extreme_probability"][index],
                )
            )
        return GeomagneticOutlook(issued_at_utc=issued, days=days, source_url=GEOMAG_OUTLOOK_URL)

    def fetch_alerts(self) -> list[OfficialAlert]:
        raw = self._fetch_json(ALERTS_URL)
        if not isinstance(raw, list):
            raise NoaaDataError("Alerts feed had an unexpected structure")
        alerts: list[OfficialAlert] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            product_id = str(item.get("product_id", "")).strip()
            message = str(item.get("message", "")).strip()
            if not self._is_geomagnetic_alert(product_id, message):
                continue
            try:
                issue_time = parse_noaa_datetime(str(item["issue_datetime"]))
            except (KeyError, TypeError, ValueError):
                continue
            alerts.append(
                OfficialAlert(
                    product_id=product_id,
                    issue_time_utc=issue_time,
                    headline=self._headline(message),
                    message=message,
                    noaa_scale=self._noaa_scale(message),
                    threshold_kp=self._threshold_kp(product_id, message),
                    valid_from_utc=self._message_time(message, ("Valid From",)),
                    valid_to_utc=self._message_time(message, ("Valid To", "Now Valid Until")),
                )
            )
        return sorted(alerts, key=lambda item: item.issue_time_utc, reverse=True)

    @staticmethod
    def _is_geomagnetic_alert(product_id: str, message: str) -> bool:
        upper = message.upper()
        if product_id in _RELEVANT_PRODUCT_IDS:
            return True
        if product_id.startswith("K") and len(product_id) >= 4:
            return True
        if product_id.startswith("A") and "GEOMAGNETIC" in upper:
            return True
        return "GEOMAGNETIC SUDDEN IMPULSE" in upper

    @staticmethod
    def _headline(message: str) -> str:
        for raw_line in message.splitlines():
            line = raw_line.strip()
            if line.startswith(_HEADLINE_PREFIXES):
                return line
        return next((line.strip() for line in message.splitlines() if line.strip()), "NOAA alert")

    @staticmethod
    def _noaa_scale(message: str) -> str | None:
        match = re.search(r"NOAA Scale:\s*([^\r\n]+)", message, flags=re.IGNORECASE)
        return match.group(1).strip() if match else None

    @staticmethod
    def _threshold_kp(product_id: str, message: str) -> int | None:
        match = re.match(r"K(\d{2})", product_id)
        if match:
            return int(match.group(1))
        match = re.search(r"Geomagnetic K-index of\s+(\d)", message, flags=re.IGNORECASE)
        return int(match.group(1)) if match else None

    @staticmethod
    def _message_time(message: str, labels: tuple[str, ...]):
        label_pattern = "|".join(re.escape(label) for label in labels)
        match = re.search(
            rf"(?:{label_pattern}):\s*(\d{{4}}\s+[A-Za-z]{{3}}\s+\d{{2}}\s+\d{{4}}\s+UTC)",
            message,
            flags=re.IGNORECASE,
        )
        if not match:
            return None
        try:
            return parse_noaa_message_datetime(match.group(1))
        except ValueError:
            return None

    def fetch_snapshot(self) -> SpaceWeatherSnapshot:
        now = utc_now()
        snapshot = SpaceWeatherSnapshot(fetched_at_utc=now)
        operations: dict[str, Callable[[], Any]] = {
            "minute_kp": self.fetch_minute_kp,
            "observed_kp": self.fetch_observed_kp,
            "forecast": self.fetch_forecast,
            "outlook": self.fetch_outlook,
            "alerts": self.fetch_alerts,
        }
        with ThreadPoolExecutor(max_workers=5, thread_name_prefix="noaa") as executor:
            futures = {executor.submit(operation): name for name, operation in operations.items()}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    setattr(snapshot, name, future.result())
                except NoaaDataError as exc:
                    snapshot.errors[name] = str(exc)
                except Exception as exc:  # defensive boundary: one source must not kill the UI update
                    snapshot.errors[name] = f"Unexpected {type(exc).__name__}: {exc}"

        snapshot.kp = select_operational_kp(
            minute=snapshot.minute_kp,
            observed=snapshot.observed_kp,
            forecast=snapshot.forecast,
            now=now,
        )
        snapshot.hold_kp_class, snapshot.hold_reason = authoritative_hold(
            observed=snapshot.observed_kp,
            alerts=snapshot.alerts,
            now=now,
        )
        if snapshot.kp is None:
            snapshot.errors["kp"] = "No usable Kp authority was available"
        elif snapshot.kp.source_kind == "minute_only":
            snapshot.warnings["kp"] = (
                "Only the developing one-minute estimate is available; it is displayed provisionally "
                "and does not drive threshold alerts."
            )
        return snapshot


def current_three_hour_point(points: list[ForecastPoint], now=None) -> ForecastPoint | None:
    now = now or utc_now()
    candidates = [
        point
        for point in points
        if point.time_utc <= now < point.period_end_utc and point.kind in {"estimated", "observed"}
    ]
    return max(candidates, key=lambda point: point.time_utc) if candidates else None


def select_operational_kp(
    minute: KpObservation | None,
    observed: KpObservation | None,
    forecast: list[ForecastPoint],
    now=None,
) -> KpObservation | None:
    """Select the value allowed to drive the primary display and threshold alerts.

    A current NOAA three-hour estimate outranks the developing minute estimate.
    If no current three-hour estimate is available, the latest completed observed
    interval is retained until a later completed observation replaces it. The
    minute value is only a visibly provisional last resort.
    """
    now = now or utc_now()
    current = current_three_hour_point(forecast, now=now)
    if current is not None:
        kind = "three_hour_current_observed" if current.kind == "observed" else "three_hour_current_estimated"
        label = (
            "NOAA current three-hour observed planetary Kp"
            if current.kind == "observed"
            else "NOAA current three-hour estimated planetary Kp"
        )
        return KpObservation(
            time_utc=current.time_utc,
            estimated_kp=current.kp,
            kp_code=f"{current.kp:.2f}",
            integer_kp=int(current.kp),
            source_kind=kind,
            source_label=label,
            source_url=FORECAST_URL,
            period_hours=3,
        )
    if observed is not None:
        return observed
    if minute is not None:
        return KpObservation(
            time_utc=minute.time_utc,
            estimated_kp=minute.estimated_kp,
            kp_code=minute.kp_code,
            integer_kp=minute.integer_kp,
            source_kind="minute_only",
            source_label="NOAA developing one-minute estimate (provisional only)",
            source_url=minute.source_url,
            source_warning="No current or completed three-hour Kp authority was available",
        )
    return None


def active_warning_max(alerts: list[OfficialAlert], now=None) -> OfficialAlert | None:
    now = now or utc_now()
    active = [alert for alert in alerts if alert.is_active(now) and alert.threshold_kp is not None]
    if not active:
        return None
    return max(active, key=lambda alert: (alert.threshold_kp or -1, alert.issue_time_utc))



def authoritative_hold(
    observed: KpObservation | None,
    alerts: list[OfficialAlert],
    now=None,
) -> tuple[int | None, str | None]:
    """Return a temporary storm-state floor without falsifying the numeric Kp.

    A storm-level completed observation remains a hold authority through the
    following three-hour interval, until a later completed observation can
    replace it. An active NOAA Kp warning can independently maintain the same
    state until its published expiration.
    """
    now = now or utc_now()
    candidates: list[tuple[int, str]] = []
    if observed is not None and observed.period_end_utc is not None:
        observed_class = kp_class(observed.estimated_kp)
        if observed_class >= 5 and observed.period_end_utc <= now < observed.period_end_utc + timedelta(hours=3):
            candidates.append((observed_class, f"latest completed observation Kp class {observed_class}"))
    warning = active_warning_max(alerts, now=now)
    if warning is not None and warning.threshold_kp is not None and warning.threshold_kp >= 5:
        candidates.append((warning.threshold_kp, f"active NOAA Kp {warning.threshold_kp} warning"))
    if not candidates:
        return None, None
    highest = max(value for value, _reason in candidates)
    reasons = [reason for value, reason in candidates if value == highest]
    return highest, " and ".join(reasons)


def observed_max(points: list[ForecastPoint], now=None, hours: int = 24) -> ForecastPoint | None:
    now = now or utc_now()
    start = now - timedelta(hours=hours)
    observed = [
        point
        for point in points
        if start <= point.time_utc <= now and point.kind == "observed"
    ]
    return max(observed, key=lambda point: (point.kp, point.time_utc.timestamp())) if observed else None

def forecast_max(points: list[ForecastPoint], now=None, hours: int = 24) -> ForecastPoint | None:
    now = now or utc_now()
    end = now + timedelta(hours=hours)
    future = [
        point
        for point in points
        if now <= point.time_utc <= end and point.kind in {"estimated", "predicted"}
    ]
    return max(future, key=lambda point: (point.kp, -point.time_utc.timestamp())) if future else None
