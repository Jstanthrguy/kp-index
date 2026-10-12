from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any


DEFAULT_CONFIG: dict[str, Any] = {
    "poll_interval_seconds": 60,
    "network_timeout_seconds": 12,
    "stale_after_minutes": 10,
    "fallback_stale_after_minutes": 360,
    "visual_threshold": 4.0,
    "notification_threshold": 5.0,
    "speech_threshold": 6.0,
    "notifications_enabled": True,
    "speech_enabled": False,
    "sound_enabled": False,
    "official_alert_notifications": True,
    "official_warning_notifications": True,
    "official_watch_notifications": False,
    "official_message_speech": False,
    "sudden_impulse_notifications": True,
    "alert_on_start_if_above_threshold": True,
    "repeat_minutes": 0,
    "rearm_below_minutes": 30,
    "quiet_hours_enabled": False,
    "quiet_hours_start": "22:00",
    "quiet_hours_end": "07:00",
    "quiet_suppresses_notifications": False,
    "quiet_suppresses_speech": True,
    "always_on_top": True,
    "autostart_enabled": False,
    "start_hidden_in_panel": False,
    "speech_rate": 0,
    "retained_alert_keys": 100,
    "appearance_palette": "operational",
    "hero_gradient_strength": "standard",
    "reduced_visual_effects": False,
}


_APPEARANCE_ENUM_DEFAULTS = {
    "appearance_palette": (
        "operational",
        frozenset(("operational", "high_contrast", "low_light")),
    ),
    "hero_gradient_strength": (
        "standard",
        frozenset(("subtle", "standard", "strong")),
    ),
}


def _xdg_path(env_name: str, fallback: str) -> Path:
    return Path(os.environ.get(env_name, str(Path.home() / fallback))).expanduser()


def config_path() -> Path:
    return _xdg_path("XDG_CONFIG_HOME", ".config") / "space-weather-monitor" / "config.json"


def state_path() -> Path:
    return _xdg_path("XDG_STATE_HOME", ".local/state") / "space-weather-monitor" / "state.json"


def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _merge_config(
    raw: dict[str, Any],
    *,
    fallback_invalid_appearance: bool = False,
) -> dict[str, Any]:
    merged = deepcopy(DEFAULT_CONFIG)
    for key, value in raw.items():
        if key in merged:
            merged[key] = value
    if (
        "start_hidden_in_panel" not in raw
        and raw.get("launch_minimized") is True
    ):
        merged["start_hidden_in_panel"] = True
    if fallback_invalid_appearance:
        for key, (default, allowed) in _APPEARANCE_ENUM_DEFAULTS.items():
            if not isinstance(merged[key], str) or merged[key] not in allowed:
                merged[key] = default
        if type(merged["reduced_visual_effects"]) is not bool:
            merged["reduced_visual_effects"] = False
    validate_config(merged)
    return merged


def validate_config(config: dict[str, Any]) -> None:
    for key in ("visual_threshold", "notification_threshold", "speech_threshold"):
        value = float(config[key])
        if not 0 <= value <= 9:
            raise ValueError(f"{key} must be between 0 and 9")
    if not 30 <= int(config["poll_interval_seconds"]) <= 3600:
        raise ValueError("poll_interval_seconds must be between 30 and 3600")
    if not 3 <= int(config["network_timeout_seconds"]) <= 60:
        raise ValueError("network_timeout_seconds must be between 3 and 60")
    if not -100 <= int(config["speech_rate"]) <= 100:
        raise ValueError("speech_rate must be between -100 and 100")
    if not 1 <= int(config["stale_after_minutes"]) <= 180:
        raise ValueError("stale_after_minutes must be between 1 and 180")
    if not 180 <= int(config["fallback_stale_after_minutes"]) <= 720:
        raise ValueError("fallback_stale_after_minutes must be between 180 and 720")
    if not 0 <= int(config["repeat_minutes"]) <= 1440:
        raise ValueError("repeat_minutes must be between 0 and 1440")
    if not 0 <= int(config["rearm_below_minutes"]) <= 1440:
        raise ValueError("rearm_below_minutes must be between 0 and 1440")
    for key in ("quiet_hours_start", "quiet_hours_end"):
        parts = str(config[key]).split(":")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError(f"{key} must use HH:MM")
        hour, minute = map(int, parts)
        if hour not in range(24) or minute not in range(60):
            raise ValueError(f"{key} must use HH:MM")
    for key, (_default, allowed) in _APPEARANCE_ENUM_DEFAULTS.items():
        if not isinstance(config[key], str) or config[key] not in allowed:
            values = ", ".join(sorted(allowed))
            raise ValueError(f"{key} must be one of: {values}")
    if type(config["reduced_visual_effects"]) is not bool:
        raise ValueError("reduced_visual_effects must be a boolean")
    for key in ("autostart_enabled", "start_hidden_in_panel"):
        if type(config[key]) is not bool:
            raise ValueError(f"{key} must be a boolean")


def load_config() -> dict[str, Any]:
    path = config_path()
    if not path.exists():
        config = deepcopy(DEFAULT_CONFIG)
        _atomic_write_json(path, config)
        return config
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Configuration root must be an object")
        return _merge_config(raw, fallback_invalid_appearance=True)
    except (OSError, json.JSONDecodeError, ValueError):
        backup = path.with_suffix(path.suffix + ".invalid")
        try:
            os.replace(path, backup)
        except OSError:
            pass
        config = deepcopy(DEFAULT_CONFIG)
        _atomic_write_json(path, config)
        return config


def save_config(config: dict[str, Any]) -> None:
    merged = _merge_config(config)
    _atomic_write_json(config_path(), merged)


def default_state() -> dict[str, Any]:
    return {
        "initialized": False,
        "last_kp": None,
        "last_kp_time": None,
        "last_provisional_kp": None,
        "last_provisional_kp_time": None,
        "channels": {
            "notification": {
                "active": False, "below_since": None, "last_emitted": None,
                "episode": 0, "highest_notified_class": None,
                "last_escalation_attempt_class": None, "acknowledged": False,
                "delivery_uncertain_episode": None,
            },
            "speech": {"active": False, "below_since": None, "last_emitted": None},
        },
        "seen_alert_keys": [],
        "muted_until": None,
    }


def load_state() -> dict[str, Any]:
    path = state_path()
    base = default_state()
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return base
    if not isinstance(raw, dict):
        return base
    for key in (
        "initialized",
        "last_kp",
        "last_kp_time",
        "last_provisional_kp",
        "last_provisional_kp_time",
        "seen_alert_keys",
        "muted_until",
    ):
        if key in raw:
            base[key] = raw[key]
    channels = raw.get("channels")
    if isinstance(channels, dict):
        for name in ("notification", "speech"):
            if isinstance(channels.get(name), dict):
                base["channels"][name].update(channels[name])
    # Treat malformed optional I2 fields conservatively, without changing the
    # legacy alert/speech state or interpreting string booleans as true.
    notification = base["channels"]["notification"]
    episode = notification.get("episode")
    if type(episode) is not int or episode < 0:
        notification["episode"] = 0
    for key in ("highest_notified_class", "last_escalation_attempt_class"):
        value = notification.get(key)
        if type(value) is not int or not 0 <= value <= 9:
            notification[key] = None
    if type(notification.get("acknowledged")) is not bool:
        notification["acknowledged"] = False
    uncertain_episode = notification.get("delivery_uncertain_episode")
    if type(uncertain_episode) is not int or uncertain_episode < 0:
        notification["delivery_uncertain_episode"] = None
    return base


def save_state(state: dict[str, Any]) -> None:
    _atomic_write_json(state_path(), state)
