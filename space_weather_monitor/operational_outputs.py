"""KPA-05B1: GTK-owner composition of the accepted journal and output lanes.

No GTK, state-file initialization, subprocess execution or migration here.
Recognition returns an immutable, single-use plan; the application renders
and records history before admitting that plan. Only one ordinary wire
transaction enters the notification state-transition owner at a time.
"""
from __future__ import annotations

import re
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite
from threading import get_ident
from time import monotonic

from .alert_engine import AlertEngine
from .models import AlertEvent
from .notification_async_transport import (
    NotificationRequest, Operation, TransactionId, TransactionResult, WAIT_CAPACITY,
)
from .notification_persistence import ExposureJournal, LoadStatus, Phase
from .notification_independent import IndependentOutcome
from .notification_reconciliation import Outcome
from .output_dispatcher import AudioDispatcher, AudioEvent, AudioStep, Channel, RequestId
from .util import in_quiet_hours, parse_noaa_datetime, utc_now

RESULT_LIMIT = 64
PERSISTENCE_RETRY_SECONDS = 5.0
SHUTDOWN_SECONDS = 5.0
POPUP_RETIREMENT_SECONDS = 3.0
FAILURE_STATUSES = frozenset(("failed", "expired", "saturated", "uncertain"))


_DIGITS = "zero one two three four five six seven eight nine".split()


def _speech_text(event: AlertEvent) -> str:
    """Speak the displayed Kp digits without changing the shared alert body."""
    body = event.body
    if event.kind in ("kp_speech", "kp_combined"):
        match = re.match(r"Planetary Kp is ([0-9])\.([0-9])([0-9])\b", body)
        if match:
            whole, first, second = (_DIGITS[int(d)] for d in match.groups())
            body = f"Planetary Kp is {whole} point {first} {second}" + body[match.end():]
    return f"{event.title}. {body}"


@dataclass(frozen=True, slots=True)
class Recognition:
    generation: int
    committed: bool
    notifications: tuple[NotificationRequest, ...]
    audio: tuple[AudioEvent, ...]


@dataclass(frozen=True, slots=True)
class OutputResult:
    identity: TransactionId | RequestId
    lane: str
    status: str
    diagnostic: str
    admitted_at: float
    finished_at: float
    started_at: float | None = None
    wire: TransactionResult | None = None
    outcome: Outcome | IndependentOutcome | None = None

    @property
    def sequence(self):
        return self.identity.sequence


class OperationalOutputs:
    def __init__(self, journal, config, audio_executor, *, notification_factory,
                 clock=monotonic, wall_clock=utc_now):
        if type(journal) is not ExposureJournal or journal.load_status is not LoadStatus.VALID:
            raise ValueError("qualified journal required")
        self._owner = get_ident()
        self._journal = journal
        self._config = deepcopy(config)
        self._engine = AlertEngine(self._config, journal.state)
        self._clock, self._wall = clock, wall_clock
        self._audio = AudioDispatcher(journal.session, audio_executor, clock=clock)
        self._notification = notification_factory(
            journal, authorize=self._authorize_wire,
            on_terminal=self._wire_terminal, on_outcome=self._signal_outcome)
        self._queue = deque()
        self._results = deque(maxlen=RESULT_LIMIT)
        self._sequence = self._wire_sequence = self._generation = self._revision = 0
        self._high_water = 0
        self._plan = None
        self._active = None
        self._active_suppression = ""
        self._retirement_attempt = None
        self._cleanup_authority = None
        self._cleanup_exhausted = False
        self._retry_at = None
        self._closing = False
        self._shutdown_deadline = None
        self._popup_cutoff = None
        self._adapter_retiring = False
        self._started = False
        self._speech_lifetime = 1 if journal.state["channels"]["speech"]["active"] else 0
        self._persistence_failure = ""
        self._notification_failure = ""

    def _check(self):
        if get_ident() != self._owner:
            raise RuntimeError("operational output owner context required")

    @property
    def state(self):
        self._check()
        return self._journal.state

    @property
    def revision(self):
        self._check()
        return self._journal.revision

    @property
    def results(self):
        self._check()
        return tuple(self._results)

    @property
    def failures(self):
        self._check()
        details = [f"{r.lane}: {r.diagnostic or r.status}" for r in self._results
                   if r.status in FAILURE_STATUSES]
        if self._persistence_failure:
            details.append(self._persistence_failure)
        if self._notification_failure:
            details.append(self._notification_failure)
        if self._journal.exposure is not None and self._journal.exposure.phase is Phase.UNRESOLVED:
            details.append("Notification exposure unresolved")
        restriction = self._notification.recovery_restriction
        if restriction:
            details.append(restriction)
        if self._audio.quarantined:
            details.append("Audio retirement uncertain")
        return tuple(dict.fromkeys(details))

    @property
    def notification_waiting(self):
        self._check()
        return len(self._queue)

    @property
    def notification_high_water(self):
        self._check()
        return self._high_water

    def start(self):
        self._check()
        if self._started or self._closing:
            raise RuntimeError("composition is single-use")
        self._started = True
        self._notification.start()

    def _record(self, identity, lane, status, detail, admitted, *, started=None,
                finished=None, wire=None, outcome=None):
        self._results.append(OutputResult(
            identity, lane, status, detail[:256], admitted,
            self._clock() if finished is None else finished, started, wire, outcome))

    def _notify_result(self, request, status, reason):
        self._record(request.identity, "notification", status, reason, request.admitted_at)

    def _audio_results(self, results):
        for r in results:
            self._record(r.identity, r.identity.channel.value, r.status.value,
                         r.diagnostic, r.admitted_at, started=r.started_at, finished=r.finished_at)

    def _next(self):
        self._sequence += 1
        return self._sequence

    def _next_wire(self):
        self._wire_sequence += 1
        return TransactionId(self._journal.session, self._wire_sequence)

    def _suppression(self, channel, origin, now, state):
        if origin == "manual":
            return ""
        enabled = {"notification": "notifications_enabled",
                   "speech": "speech_enabled", "tone": "sound_enabled"}[channel]
        if not self._config.get(enabled, False):
            return "channel disabled"
        muted = state.get("muted_until")
        if muted:
            try:
                if now < parse_noaa_datetime(str(muted)):
                    return "muted"
            except ValueError:
                pass
        if channel != "tone" and self._config.get("quiet_hours_enabled") and self._config.get(
                "quiet_suppresses_notifications" if channel == "notification" else "quiet_suppresses_speech"):
            if in_quiet_hours(now.astimezone(), str(self._config["quiet_hours_start"]),
                              str(self._config["quiet_hours_end"])):
                return "quiet hours"
        return ""

    def _freeze(self, event, now, state, *, manual=None):
        seq, admitted = self._next(), self._clock()
        origin = "manual" if manual else "production"
        kp = event.kind in ("kp_notification", "kp_speech", "kp_combined")
        channel = state["channels"]["notification"]
        key = str(event.metadata.get("key", "")) if event.kind == "official_alert" else ""
        category = event.metadata.get("kp_class") if kp else None
        notification = audio = None
        if event.allow_notification and manual != "speech":
            notification = NotificationRequest(
                TransactionId(self._journal.session, seq), Operation.PUBLISH, origin, event.kind,
                admitted, self._revision, self._generation, title=event.title, body=event.body,
                urgency=event.urgency, official_key=key, episode=channel["episode"] if kp else None,
                kp_class=category, suppression=self._suppression("notification", origin, now, state))
        steps = []
        if event.allow_speech and manual != "notification":
            steps.append(AudioStep(Channel.SPEECH, _speech_text(event),
                                   int(self._config["speech_rate"]),
                                   self._suppression("speech", origin, now, state)))
        # Preserve critical tone eligibility independently of quiet hours.
        if not manual and event.urgency == "critical" and self._config.get("sound_enabled"):
            steps.append(AudioStep(Channel.TONE, suppression=self._suppression("tone", origin, now, state)))
        if steps:
            # Speech has its own recognition lifetime: the notification episode
            # may be inactive or advance at a different threshold.
            lifetime = (self._speech_lifetime if event.kind in ("kp_speech", "kp_combined")
                        else channel["episode"]) if kp else None
            audio = AudioEvent(self._journal.session, seq, origin, event.kind, event.title,
                               event.body, event.urgency, self._revision, self._generation,
                               admitted, tuple(steps), key, lifetime, category)
        return notification, audio

    def persist_recognition(self, state, *, revision):
        self._check()
        self._discard_plan("superseded recognition")
        before = self.state["channels"]["speech"]["active"]
        result = self._notification.persist_recognition(state, revision=revision)
        if before != self.state["channels"]["speech"]["active"]:
            self._speech_lifetime += 1
        self._persistence_failure = "" if result.committed else "State persistence failed: " + result.detail[:200]
        self._invalidate_pending()
        return result

    def recognize(self, snapshot, *, now=None):
        self._check()
        if self._closing:
            raise RuntimeError("composition closing")
        now = now or self._wall()
        self._generation += 1
        self._engine.state = self.state
        revision = self.revision
        events = self._engine.update(snapshot, now)
        result = self.persist_recognition(self._engine.state, revision=revision)
        notifications, audio = [], []
        for event in events:
            n, a = self._freeze(event, now, self.state)
            if n is not None:
                notifications.append(n)
            if a is not None:
                audio.append(a)
        self._plan = Recognition(self._generation, result.committed, tuple(notifications), tuple(audio))
        return self._plan

    def admit(self, plan):
        self._check()
        if plan is not self._plan or plan is None or self._closing:
            return False
        self._plan = None
        if not plan.committed or self._journal.dirty:
            for n in plan.notifications:
                self._notify_result(n, "failed", "recognition not committed")
            for a in plan.audio:
                for ordinal, step in enumerate(a.steps):
                    self._record(a.request(ordinal).identity, step.channel.value, "failed",
                                 "recognition not committed", a.admitted_at)
            return False
        for n in plan.notifications:
            self._enqueue(n)
        for a in plan.audio:
            self._audio_results(self._audio.submit(a).results)
        return True

    def _discard_plan(self, reason):
        plan, self._plan = self._plan, None
        if plan is not None:
            for n in plan.notifications:
                self._notify_result(n, "cancelled", reason)
            for a in plan.audio:
                for ordinal, step in enumerate(a.steps):
                    self._record(a.request(ordinal).identity, step.channel.value,
                                 "cancelled", reason, a.admitted_at)

    def _enqueue(self, request):
        reason = request.suppression or self._notification_policy(request)
        if reason:
            self._notify_result(request, "suppressed", reason)
        elif self._notification.stopped:
            self._notify_result(request, "failed", "notification adapter unavailable")
        elif len(self._queue) >= WAIT_CAPACITY:
            self._notify_result(request, "saturated", "notification queue full")
        else:
            self._queue.append(request)
            self._high_water = max(self._high_water, len(self._queue))

    def _notification_policy(self, request):
        if self._closing:
            return "composition closing"
        state = self.state
        reason = self._suppression("notification", request.origin, self._wall(), state)
        if reason:
            return reason
        if request.episode is not None:
            channel = state["channels"]["notification"]
            if not channel["active"] or channel["episode"] != request.episode:
                return "notification episode retired"
            highest = channel["highest_notified_class"]
            if channel["acknowledged"] and (highest is None or request.kp_class <= highest):
                return "notification acknowledged"
        return ""

    def _audio_policy(self, request):
        if self._closing:
            return "composition closing"
        event = request.event
        state = self.state
        reason = self._suppression(request.step.channel.value, event.origin, self._wall(), state)
        if reason:
            return reason
        if event.kp_episode is not None:
            if event.kind in ("kp_speech", "kp_combined"):
                if not state["channels"]["speech"]["active"] or event.kp_episode != self._speech_lifetime:
                    return "speech recognition lifetime retired"
            else:
                channel = state["channels"]["notification"]
                if not channel["active"] or channel["episode"] != event.kp_episode:
                    return "notification episode retired"
        return None

    def _invalidate_pending(self):
        retained = deque()
        for request in self._queue:
            reason = self._notification_policy(request)
            if reason:
                self._notify_result(request, "suppressed", reason)
            else:
                retained.append(request)
        self._queue = retained
        if self._active is not None:
            original, wire = self._active
            if wire.operation is Operation.PUBLISH:
                self._active_suppression = self._active_suppression or self._notification_policy(original)
        self._audio_results(self._audio.retire_pending(
            lambda r: self._audio_policy(r) is not None, "current policy retired pending audio"))

    def update_config(self, config):
        self._check()
        self._discard_plan("configuration changed before admission")
        self._config = deepcopy(config)
        self._engine.config = self._config
        self._revision += 1
        self._invalidate_pending()

    def manual(self, channel):
        self._check()
        if self._closing or channel not in ("notification", "speech"):
            return None
        self._discard_plan("manual control before recognition admission")
        if channel == "notification":
            event = AlertEvent("test", "Space Weather Monitor test",
                               "Desktop notifications are working.", allow_notification=True)
        else:
            event = AlertEvent("test", "Space weather monitor test",
                               "Spoken alerts are working.", allow_notification=False, allow_speech=True)
        n, a = self._freeze(event, self._wall(), self.state, manual=channel)
        if n is not None:
            self._enqueue(n)
        if a is not None:
            self._audio_results(self._audio.submit(a).results)
        return n.identity if n is not None else a.request(0).identity

    def _authorize_wire(self, wire):
        self._check()
        if self._active is None or self._active[1] is not wire:
            return "unregistered composition request"
        return self._active_suppression or self._notification_policy(self._active[0]) or None

    def _wire_terminal(self, result, outcome):
        self._check()
        if self._active is None or result.identity != self._active[1].identity:
            return
        original, _wire = self._active
        status = result.status.value
        kind = outcome.kind.value if outcome is not None else ""
        if kind in ("uncertain", "independent_uncertain", "independent_collision"):
            status = "uncertain"
        elif status == "completed" and kind not in (
                "adopted", "replaced", "closed", "independent_published", "independent_closed"):
            status = "uncertain"
        self._record(original.identity, "notification", status,
                     result.diagnostic or kind, original.admitted_at,
                     started=result.started_at, finished=result.finished_at,
                     wire=result, outcome=outcome)
        self._active = None
        self._active_suppression = ""

    def _signal_outcome(self, outcome):
        self._check()
        # Transaction outcomes are reported by _wire_terminal, not twice.
        if outcome.identity is None and outcome.kind.value == "uncertain":
            self._notification_failure = "Notification closure uncertain"

    @staticmethod
    def _slot_fields(slot):
        return dict(notification_id=slot.notification_id, expected_owner=slot.owner,
                    owner_epoch=slot.owner_epoch, slot_generation=slot.generation)

    def _dispatch(self, original, wire):
        self._active = (original, wire)
        self._active_suppression = ""
        if not self._notification.submit(wire) and self._active is not None:
            self._notify_result(original, "failed", "notification admission rejected")
            self._active = None

    def _dispatch_notification(self):
        if (not self._notification.idle or self._active is not None
                or self._journal.dirty):
            return
        slot = self._notification.retirement_slot
        channel = self.state["channels"]["notification"]
        if slot is not None and (not channel["active"] or slot.episode != channel["episode"]):
            self._retire_slot(slot)
            return
        if not self._queue:
            return
        original = self._queue.popleft()
        reason = self._notification_policy(original)
        if reason:
            self._notify_result(original, "suppressed", reason)
            return
        fields = {}
        if original.episode is not None and slot is not None and slot.episode == original.episode:
            fields = self._slot_fields(slot)
        self._dispatch(original, replace(original, identity=self._next_wire(), **fields))

    def _retire_slot(self, slot):
        if self._retirement_attempt == slot:
            return False
        self._retirement_attempt = slot
        original = NotificationRequest(
            TransactionId(self._journal.session, self._next()), Operation.CLOSE,
            "control", "kp_retirement", self._clock(), self._revision,
            self._generation, episode=slot.episode, **self._slot_fields(slot))
        self._dispatch(original, replace(original, identity=self._next_wire()))
        return True

    def _recover_notification(self):
        """Use only the existing qualified cleanup group; never replay Notify."""
        exposure = self._journal.exposure
        if exposure is None or exposure.phase is not Phase.UNRESOLVED:
            self._cleanup_authority = None
            self._cleanup_exhausted = False
            return False
        if self._journal.dirty or not self._notification.ready:
            return False
        if self._cleanup_authority is None:
            self._cleanup_authority = self._notification.begin_cleanup()
            if self._cleanup_authority is None:
                return False
            self._cleanup_exhausted = False
        authority = self._cleanup_authority
        if self._clock() >= authority.deadline:
            return False
        if self._notification.resolve_cleanup() is not None:
            self._cleanup_authority = None
            self._cleanup_exhausted = False
            return True
        if self._notification.idle and not self._cleanup_exhausted:
            # The qualified group itself rejects duplicate or unsafe IDs.
            if self._notification.queue_cleanup(self._next_wire()) is None:
                self._cleanup_exhausted = True
        return True

    def _retry_state(self):
        if not self._journal.dirty:
            self._retry_at = None
            return
        now = self._clock()
        if self._retry_at is None:
            self._retry_at = now + PERSISTENCE_RETRY_SECONDS
        elif now >= self._retry_at:
            self._retry_at = now + PERSISTENCE_RETRY_SECONDS
            self._notification.retry_persistence()

    def _begin_adapter_shutdown(self):
        if not self._adapter_retiring:
            self._adapter_retiring = True
            self._notification.begin_shutdown(deadline=self._shutdown_deadline)

    def _shutdown_popup_turn(self):
        if self._adapter_retiring:
            return
        if self._clock() >= self._popup_cutoff or not self._notification.ready:
            self._begin_adapter_shutdown()
            return
        if self._active is not None or not self._notification.idle:
            return
        if self._journal.dirty:
            self._begin_adapter_shutdown()
            return
        if self._recover_notification():
            return
        slot = self._notification.retirement_slot
        if slot is not None and self._retire_slot(slot):
            return
        # No qualified close is available, or the single attempt settled.
        self._begin_adapter_shutdown()

    def pump(self):
        self._check()
        if self._closing and self._clock() >= self._popup_cutoff:
            self._begin_adapter_shutdown()
        self._notification.pump()
        self._audio_results(self._audio.advance(self._audio_policy))
        if not self._closing:
            self._retry_state()
        if self._journal.dirty:
            self._persistence_failure = "State persistence uncommitted"
        elif self._persistence_failure:
            self._persistence_failure = ""
        if self._notification.stopped and self._notification.diagnostic:
            self._notification_failure = self._notification.diagnostic
        while self._queue and (self._clock() >= self._queue[0].queue_deadline or self._notification.stopped):
            request = self._queue.popleft()
            if self._clock() >= request.queue_deadline:
                self._notify_result(request, "expired", "notification queue deadline")
            else:
                self._notify_result(request, "failed", "notification adapter unavailable")
        if self._closing:
            self._shutdown_popup_turn()
        elif not self._recover_notification():
            self._dispatch_notification()

    @property
    def shutdown_complete(self):
        self._check()
        return (self._closing and self._notification.stopped
                and self._notification.retirement_complete and self._audio.shutdown_complete
                and not self._journal.dirty and self._journal.exposure is None
                and not self._notification.external_uncertainty)

    @property
    def shutdown_overrun(self):
        self._check()
        return (self._notification.overrun or self._audio.shutdown_overrun
                or (self._notification.stopped and not self._notification.retirement_complete))

    def begin_shutdown(self, *, deadline=None):
        self._check()
        if self._closing:
            return
        now = self._clock()
        if deadline is not None and (
                type(deadline) not in (int, float) or not isfinite(deadline) or deadline < 0):
            raise ValueError("invalid shutdown deadline")
        self._shutdown_deadline = min(now + SHUTDOWN_SECONDS, deadline) if deadline is not None else now + SHUTDOWN_SECONDS
        self._popup_cutoff = max(now, self._shutdown_deadline - (SHUTDOWN_SECONDS - POPUP_RETIREMENT_SECONDS))
        self._closing = True
        self._discard_plan("shutdown before admission")
        while self._queue:
            self._notify_result(self._queue.popleft(), "cancelled", "shutdown")
        self._audio_results(self._audio.begin_shutdown())
        self._shutdown_popup_turn()
