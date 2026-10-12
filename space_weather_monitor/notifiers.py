from __future__ import annotations

import shutil
import subprocess
from datetime import datetime
from typing import Any, Callable

from .notification_transport import NotificationOwnerChangedBeforePublish, NotificationTransport
from .models import AlertEvent
from .util import in_quiet_hours, parse_noaa_datetime, utc_now


class Notifier:
    def __init__(self, config: dict[str, Any], state: dict[str, Any]) -> None:
        self.config = config
        self.state = state
        self._transport: NotificationTransport | None = None
        self._slot_id: int | None = None
        self._slot_episode: int | None = None
        self._blocked_episode: int | None = None
        self._acknowledgment_callback: Callable[[], None] | None = None

    def set_acknowledgment_callback(self, callback: Callable[[], None]) -> None:
        # Persist both confirmed acknowledgment and conservative uncertainty.
        self._acknowledgment_callback = callback

    def _block_uncertain_episode(self, episode: int) -> None:
        """Persist ambiguous notification outcome, never a transient D-Bus ID."""
        self._blocked_episode = episode
        channel = self.state["channels"]["notification"]
        channel["delivery_uncertain_episode"] = episode
        if self._acknowledgment_callback:
            self._acknowledgment_callback()

    def sync_episode(self) -> list[str]:
        """Retire an owned Kp bubble when authoritative re-arm ends its episode."""
        channel = self.state["channels"]["notification"]
        episode = channel.get("episode", 0)
        active = bool(channel.get("active"))
        if self._blocked_episode != episode:
            self._blocked_episode = None
        if self._slot_id is None or (active and self._slot_episode == episode):
            return []
        old_id = self._slot_id
        self._slot_id = None
        self._slot_episode = None
        if self._transport is None:
            return []
        try:
            self._transport.close(old_id)
        except Exception as exc:
            # Unknown slot visibility: do not risk opening a second bubble.
            self._block_uncertain_episode(episode)
            return [f"Kp notification closure uncertain: {exc}"]
        return []

    def shutdown(self) -> None:
        transport = self._transport
        self._transport = None
        if transport is None:
            return
        if self._slot_id is not None:
            try:
                transport.close(self._slot_id)
            except Exception:
                pass
        self._slot_id = None
        self._slot_episode = None
        transport.shutdown()

    def _on_owner_changed(self, _old: str | None, _new: str | None) -> None:
        self._slot_id = None
        self._slot_episode = None
        # A confirmed replacement of a previously known daemon retires its
        # notification IDs. First acquisition (None -> owner) on application
        # restart must NOT erase a persisted uncertain closure.
        if _old is not None or (self._blocked_episode is not None and _new is not None):
            # In the current process, an observed service recovery after a
            # failed attempt also proves the old daemon epoch is gone.
            self._blocked_episode = None
            channel = self.state["channels"]["notification"]
            if channel.get("delivery_uncertain_episode") is not None:
                channel["delivery_uncertain_episode"] = None
                if self._acknowledgment_callback:
                    self._acknowledgment_callback()

    def _on_kp_closed(self, notification_id: int, reason: int) -> None:
        if notification_id != self._slot_id:
            return
        episode = self._slot_episode
        self._slot_id = None
        self._slot_episode = None
        channel = self.state["channels"]["notification"]
        if not channel.get("active") or channel.get("episode") != episode:
            return
        if reason == 2:
            channel["acknowledged"] = True
            if self._acknowledgment_callback:
                self._acknowledgment_callback()
        elif reason not in (1, 3):
            self._block_uncertain_episode(episode)

    def _notify_kp(self, event: AlertEvent) -> str | None:
        channel = self.state["channels"]["notification"]
        episode = channel.get("episode", 0)
        category = event.metadata.get("kp_class")
        highest = channel.get("highest_notified_class")
        escalation = (
            type(category) is int and type(highest) is int and category > highest
        )
        if (
            self._blocked_episode == episode
            or channel.get("delivery_uncertain_episode") == episode
            or (channel.get("acknowledged") and not escalation)
        ):
            return None
        if not channel.get("active"):
            return None
        try:
            if self._transport is None:
                self._transport = NotificationTransport(
                    self._on_kp_closed, on_owner_changed=self._on_owner_changed,
                )
            try:
                ident = self._transport.publish(
                    event.title, event.body, urgency=event.urgency,
                    replace_id=self._slot_id or 0,
                )
            except NotificationOwnerChangedBeforePublish:
                # A different daemon owns the service, and the stale ID was
                # rejected before any Notify request. A new slot is safe.
                # Do not retry ambiguous in-flight or post-send failures.
                ident = self._transport.publish(
                    event.title, event.body, urgency=event.urgency,
                    replace_id=0,
                )
        except Exception as exc:
            self._block_uncertain_episode(episode)
            return f"Kp notification replacement/delivery uncertain: {exc}"
        self._slot_id = ident
        self._slot_episode = episode
        notified_class = event.metadata.get("kp_class")
        if type(notified_class) is int:
            previous = channel.get("highest_notified_class")
            if previous is None or notified_class > previous:
                channel["highest_notified_class"] = notified_class
                channel["acknowledged"] = False
        return None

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
                if event.kind in ("kp_notification", "kp_combined"):
                    error = self._notify_kp(event)
                else:
                    # NOAA official messages and operator tests remain independent.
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
