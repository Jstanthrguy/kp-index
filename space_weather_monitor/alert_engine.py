from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .models import AlertEvent, KpObservation, OfficialAlert, SpaceWeatherSnapshot
from .util import kp_class, kp_to_g_level, parse_noaa_datetime, utc_now


class AlertEngine:
    def __init__(self, config: dict[str, Any], state: dict[str, Any]) -> None:
        self.config = config
        self.state = state
        self._official_baselined = False

    def update(self, snapshot: SpaceWeatherSnapshot, now: datetime | None = None) -> list[AlertEvent]:
        now = now or utc_now()
        events: list[AlertEvent] = []
        first_update = not bool(self.state.get("initialized"))

        if snapshot.kp is not None:
            if snapshot.kp.drives_threshold_alerts:
                events.extend(self._evaluate_kp(snapshot.kp, now, first_update, snapshot.hold_kp_class))
                self.state["last_kp"] = snapshot.kp.estimated_kp
                self.state["last_kp_time"] = snapshot.kp.time_utc.isoformat()
            else:
                self.state["last_provisional_kp"] = snapshot.kp.estimated_kp
                self.state["last_provisional_kp_time"] = snapshot.kp.time_utc.isoformat()

        # Official feed readiness is process-local and independent of Kp startup.
        # A valid empty feed establishes the baseline; acquisition errors do not.
        if "alerts" not in snapshot.errors and "client" not in snapshot.errors:
            events.extend(self._evaluate_official_alerts(
                snapshot.alerts, not self._official_baselined))
            self._official_baselined = True
        self.state["initialized"] = True
        return events

    def _evaluate_kp(
        self,
        observation: KpObservation,
        now: datetime,
        first_update: bool,
        hold_kp_class: int | None = None,
    ) -> list[AlertEvent]:
        kp = observation.estimated_kp
        category = kp_class(kp)
        events: list[AlertEvent] = []
        for channel in ("notification", "speech"):
            threshold = float(self.config[f"{channel}_threshold"])
            enabled = bool(self.config[f"{channel}s_enabled"] if channel == "notification" else self.config["speech_enabled"])
            channel_state = self.state["channels"][channel]
            active = bool(channel_state.get("active"))

            if channel == "notification" and category >= threshold:
                if not active:
                    # Only the existing authoritative re-arm creates a new episode.
                    channel_state["episode"] = int(channel_state.get("episode", 0)) + 1
                    channel_state["highest_notified_class"] = None
                    channel_state["last_escalation_attempt_class"] = None
                    channel_state["acknowledged"] = False
                    channel_state["delivery_uncertain_episode"] = None
                elif not channel_state.get("episode"):
                    # Migration of an already-active pre-I2 channel.
                    channel_state["episode"] = 1

            if category >= threshold:
                channel_state["below_since"] = None
                should_emit = enabled and not active
                if first_update and not self.config.get("alert_on_start_if_above_threshold", True):
                    should_emit = False
                repeat_minutes = int(self.config.get("repeat_minutes", 0))
                if enabled and active and repeat_minutes > 0 and channel_state.get("last_emitted"):
                    last_emitted = parse_noaa_datetime(channel_state["last_emitted"])
                    if now - last_emitted >= timedelta(minutes=repeat_minutes):
                        should_emit = True
                if channel == "notification" and enabled and active:
                    highest = channel_state.get("highest_notified_class")
                    attempted = channel_state.get("last_escalation_attempt_class")
                    if (
                        highest is not None
                        and category > highest
                        and (attempted is None or category > attempted)
                    ):
                        # A real higher conventional class bypasses repeat timing.
                        should_emit = True
                        channel_state["last_escalation_attempt_class"] = category
                if should_emit:
                    level, label = kp_to_g_level(kp)
                    events.append(
                        AlertEvent(
                            kind=f"kp_{channel}",
                            title=f"Geomagnetic activity: {label}",
                            body=(
                                f"Planetary Kp is {kp:.2f} (Kp class {category}) "
                                f"from {observation.source_label}."
                            ),
                            urgency="critical" if level >= 2 else "normal",
                            allow_notification=(channel == "notification"),
                            allow_speech=(channel == "speech"),
                            metadata={
                                "kp": kp,
                                "kp_class": category,
                                "threshold": threshold,
                                "channel": channel,
                                "source_kind": observation.source_kind,
                            },
                        )
                    )
                    channel_state["last_emitted"] = now.isoformat()
                channel_state["active"] = True
                continue

            if hold_kp_class is not None and hold_kp_class >= threshold:
                # A completed storm observation or active NOAA warning prevents
                # a lower developing/current estimate from re-arming an already
                # active channel. It does not itself create a duplicate threshold
                # notification; official warning messages are handled separately.
                if active:
                    channel_state["below_since"] = None
                continue

            if not active:
                channel_state["below_since"] = None
                continue

            below_since_raw = channel_state.get("below_since")
            if not below_since_raw:
                channel_state["below_since"] = now.isoformat()
                continue
            below_since = parse_noaa_datetime(below_since_raw)
            if now - below_since >= timedelta(minutes=int(self.config.get("rearm_below_minutes", 30))):
                channel_state["active"] = False
                channel_state["below_since"] = None
                channel_state["last_emitted"] = None
        return self._coalesce(events)

    def _evaluate_official_alerts(self, alerts: list[OfficialAlert], first_update: bool) -> list[AlertEvent]:
        seen = list(self.state.get("seen_alert_keys", []))
        seen_set = set(seen)
        events: list[AlertEvent] = []
        for alert in reversed(alerts):
            if alert.key in seen_set:
                continue
            if not first_update and self._official_alert_enabled(alert):
                urgent = (alert.product_id.startswith("K") and alert.product_id.endswith("A")) or "SUDDEN IMPULSE" in alert.headline.upper()
                events.append(
                    AlertEvent(
                        kind="official_alert",
                        title="NOAA space-weather message",
                        body=alert.headline,
                        urgency="critical" if urgent else "normal",
                        allow_notification=True,
                        allow_speech=bool(self.config.get("official_message_speech", False)),
                        metadata={"product_id": alert.product_id, "key": alert.key},
                    )
                )
            seen.append(alert.key)
            seen_set.add(alert.key)

        retain = max(10, int(self.config.get("retained_alert_keys", 100)))
        self.state["seen_alert_keys"] = seen[-retain:]
        return events

    def _official_alert_enabled(self, alert: OfficialAlert) -> bool:
        headline = alert.headline.upper()
        if "SUDDEN IMPULSE" in headline:
            return bool(self.config.get("sudden_impulse_notifications", True))
        if headline.startswith("ALERT:"):
            return bool(self.config.get("official_alert_notifications", True))
        if "WARNING:" in headline:
            return bool(self.config.get("official_warning_notifications", True))
        if headline.startswith("WATCH:"):
            return bool(self.config.get("official_watch_notifications", False))
        return False

    @staticmethod
    def _coalesce(events: list[AlertEvent]) -> list[AlertEvent]:
        notifications = [i for i, event in enumerate(events)
                         if event.kind == "kp_notification" and event.allow_notification
                         and not event.allow_speech]
        speeches = [i for i, event in enumerate(events)
                    if event.kind == "kp_speech" and event.allow_speech
                    and not event.allow_notification]
        if len(notifications) != 1 or len(speeches) != 1:
            return events
        ni, si = notifications[0], speeches[0]
        notification, speech = events[ni], events[si]
        kp = notification.metadata.get("kp")
        if (kp is None or kp != speech.metadata.get("kp")
                or notification.metadata.get("kp_class") != speech.metadata.get("kp_class")
                or notification.metadata.get("source_kind") != speech.metadata.get("source_kind")
                or (notification.title, notification.body, notification.urgency)
                != (speech.title, speech.body, speech.urgency)):
            return events
        combined = AlertEvent(
            kind="kp_combined",
            title=notification.title,
            body=notification.body,
            urgency=notification.urgency,
            allow_notification=True,
            allow_speech=True,
            metadata=notification.metadata,
        )
        first, second = sorted((ni, si))
        return [combined if i == first else event
                for i, event in enumerate(events) if i != second]
