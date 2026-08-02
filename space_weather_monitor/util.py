from __future__ import annotations

import math
from datetime import datetime, time, timezone

UTC = timezone.utc


# Readable colors on the application's dark background. Values between stops
# are linearly interpolated, giving the displayed Kp number a continuous scale.
_KP_COLOR_STOPS: tuple[tuple[float, tuple[int, int, int]], ...] = (
    (0.0, (125, 211, 252)),  # light blue
    (2.0, (94, 234, 212)),   # cyan/teal
    (4.0, (163, 230, 53)),   # green
    (5.0, (250, 204, 21)),   # yellow / nominal Kp 5
    (6.0, (251, 146, 60)),   # orange
    (7.0, (248, 113, 113)),  # red
    (8.0, (232, 121, 249)),  # magenta
    (9.0, (192, 132, 252)),  # violet
)


def parse_noaa_datetime(value: str) -> datetime:
    """Parse NOAA's common UTC timestamp variants."""
    value = value.strip().lstrip("\ufeff")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_noaa_message_datetime(value: str) -> datetime:
    """Parse message timestamps such as '2026 Aug 02 1745 UTC'."""
    return datetime.strptime(value.strip(), "%Y %b %d %H%M UTC").replace(tzinfo=UTC)


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def kp_class(kp: float) -> int:
    """Map NOAA third-step Kp values to the conventional integer Kp class.

    Examples: 4.67 is Kp 5-, 5.33 is Kp 5+, and 5.67 is Kp 6-.
    """
    return min(9, max(0, int(math.floor(float(kp) + 0.5 + 1e-9))))


def kp_to_g_level(kp: float) -> tuple[int, str]:
    category = kp_class(kp)
    if category < 5:
        return 0, "Below G1"
    level = min(5, category - 4)
    labels = {
        1: "G1 Minor",
        2: "G2 Moderate",
        3: "G3 Strong",
        4: "G4 Severe",
        5: "G5 Extreme",
    }
    return level, labels[level]


def kp_color_hex(kp: float) -> str:
    """Return a continuous, dark-theme-readable color for Kp 0 through 9."""
    value = min(9.0, max(0.0, float(kp)))
    for index in range(len(_KP_COLOR_STOPS) - 1):
        left_value, left_rgb = _KP_COLOR_STOPS[index]
        right_value, right_rgb = _KP_COLOR_STOPS[index + 1]
        if left_value <= value <= right_value:
            span = right_value - left_value
            ratio = 0.0 if span == 0 else (value - left_value) / span
            rgb = tuple(round(left + (right - left) * ratio) for left, right in zip(left_rgb, right_rgb))
            return "#{:02x}{:02x}{:02x}".format(*rgb)
    rgb = _KP_COLOR_STOPS[-1][1]
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def in_quiet_hours(now_local: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    start = time.fromisoformat(start_hhmm)
    end = time.fromisoformat(end_hhmm)
    current = now_local.timetz().replace(tzinfo=None)
    if start == end:
        return True
    if start < end:
        return start <= current < end
    return current >= start or current < end


def human_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"
