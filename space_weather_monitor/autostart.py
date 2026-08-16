from __future__ import annotations

import os
import shutil
from pathlib import Path


AUTOSTART_FILENAME = "space-weather-monitor.desktop"
MANAGED_MARKER = "X-Kp-Index-Managed=true"


class AutostartError(OSError):
    """Base error for operator-visible autostart synchronization failures."""


class AutostartConflictError(AutostartError):
    """Raised when the target path is owned by something other than Kp Index."""


def xdg_config_home(environment: dict[str, str] | None = None) -> Path:
    values = os.environ if environment is None else environment
    configured = values.get("XDG_CONFIG_HOME")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".config"


def autostart_path(
    *,
    config_home: Path | None = None,
    environment: dict[str, str] | None = None,
) -> Path:
    root = config_home if config_home is not None else xdg_config_home(environment)
    return Path(root) / "autostart" / AUTOSTART_FILENAME


def is_managed_entry(content: str) -> bool:
    return any(line.strip() == MANAGED_MARKER for line in content.splitlines())


def resolve_launcher(
    launcher: str | os.PathLike[str] | None = None,
) -> Path:
    candidate = Path(launcher).expanduser() if launcher is not None else None
    if candidate is None:
        discovered = shutil.which("space-weather-monitor")
        if discovered is None:
            raise AutostartError(
                "Cannot enable login startup: no stable space-weather-monitor "
                "launcher is available on PATH."
            )
        candidate = Path(discovered)
    if not candidate.is_absolute():
        raise AutostartError("The login-startup launcher must be an absolute path.")
    resolved = candidate.resolve()
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise AutostartError(
            f"Cannot enable login startup: launcher is not executable: {resolved}"
        )
    return resolved


def _desktop_exec(path: Path) -> str:
    escaped = str(path).replace("\\", "\\\\")
    for character in ('"', "`", "$"):
        escaped = escaped.replace(character, f"\\{character}")
    return f'"{escaped}"'


def render_desktop_entry(launcher: Path) -> str:
    return "\n".join(
        (
            "[Desktop Entry]",
            "Type=Application",
            "Name=Kp Index",
            "Comment=Monitor NOAA planetary Kp and geomagnetic alerts",
            f"Exec={_desktop_exec(launcher)}",
            "Icon=weather-severe-alert",
            "Terminal=false",
            "X-GNOME-Autostart-enabled=true",
            "Hidden=false",
            MANAGED_MARKER,
            "",
        )
    )


def _read_existing(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise AutostartError(f"Cannot inspect login-startup entry: {exc}") from exc


def _write_managed_entry(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        raise AutostartError(f"Cannot write login-startup entry: {exc}") from exc


def synchronize_autostart(
    enabled: bool,
    *,
    launcher: str | os.PathLike[str] | None = None,
    config_home: Path | None = None,
    environment: dict[str, str] | None = None,
) -> Path:
    """Synchronize the managed user entry without touching foreign files."""
    path = autostart_path(config_home=config_home, environment=environment)
    existing = _read_existing(path)
    if enabled:
        if existing is not None and not is_managed_entry(existing):
            raise AutostartConflictError(
                f"Cannot enable login startup: {path} already exists and is not "
                "a Kp Index-managed entry."
            )
        resolved_launcher = resolve_launcher(launcher)
        _write_managed_entry(path, render_desktop_entry(resolved_launcher))
        return path

    if existing is None:
        return path
    if not is_managed_entry(existing):
        raise AutostartConflictError(
            f"Cannot disable login startup: {path} exists but is not a "
            "Kp Index-managed entry. The foreign file was preserved."
        )
    try:
        path.unlink()
    except OSError as exc:
        raise AutostartError(f"Cannot disable login startup: {exc}") from exc
    return path
