from __future__ import annotations

import shutil
import subprocess
from datetime import datetime
from typing import Any

from .models import AlertEvent
from .util import in_quiet_hours, parse_noaa_datetime, utc_now


class Notifier:
    def __init__(self, config: dict[str, Any], state: dict[str, Any]) -> None:
        self.config = config
        self.state = state

    def deliver(self, event: AlertEvent, now: datetime | None = None, bypass_suppression: bool = False) -> list[str]:
        now = now or utc_now()
        failures: list[str] = []
        muted = False if bypass_suppression else self._is_muted(now)
        quiet = (not bypass_suppression) and bool(self.config.get("quiet_hours_enabled")) and in_quiet_hours(
            now.astimezone(),
            str(self.config["quiet_hours_start"]),
            str(self.config["quiet_hours_end"]),
        )

        if event.allow_notification and self.config.get("notifications_enabled", True):
            if not muted and not (quiet and self.config.get("quiet_suppresses_notifications", False)):
                error = self._notify(event.title, event.body, event.urgency)
                if error:
                    failures.append(error)

        if event.allow_speech and self.config.get("speech_enabled", False):
            if not muted and not (quiet and self.config.get("quiet_suppresses_speech", True)):
                error = self._speak(f"{event.title}. {event.body}")
                if error:
                    failures.append(error)

        if self.config.get("sound_enabled", False) and not muted and event.urgency == "critical":
            error = self._sound()
            if error:
                failures.append(error)
        return failures

    def _is_muted(self, now: datetime) -> bool:
        muted_until = self.state.get("muted_until")
        if not muted_until:
            return False
        try:
            return now < parse_noaa_datetime(str(muted_until))
        except ValueError:
            self.state["muted_until"] = None
            return False

    @staticmethod
    def _run(command: list[str], timeout: int = 20) -> str | None:
        try:
            completed = subprocess.run(
                command,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        if completed.returncode != 0:
            return completed.stderr.strip() or f"{command[0]} exited {completed.returncode}"
        return None

    def _notify(self, title: str, body: str, urgency: str) -> str | None:
        executable = shutil.which("notify-send")
        if not executable:
            return "notify-send is not installed"
        return self._run(
            [
                executable,
                "--app-name=Space Weather Monitor",
                f"--urgency={urgency}",
                "--icon=weather-severe-alert",
                title,
                body,
            ]
        )

    def _speak(self, message: str) -> str | None:
        executable = shutil.which("spd-say")
        if not executable:
            return "spd-say is not installed"
        rate = int(self.config.get("speech_rate", 0))
        return self._run([executable, "--wait", "--rate", str(rate), message], timeout=45)

    def _sound(self) -> str | None:
        executable = shutil.which("canberra-gtk-play")
        if not executable:
            return "canberra-gtk-play is not installed"
        return self._run([executable, "--id=dialog-warning", "--description=Space weather alert"])
