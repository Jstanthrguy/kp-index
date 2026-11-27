"""Isolated KPA-03 audio foundation; no GTK, subprocess or alert-state access.

The creating thread owns admission, policy, result consumption and shutdown.
The executor is injected; it must report request-local retirement truth.
Call advance() regularly from the owner context. No worker callback into it.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
import math
from queue import Empty, Full, Queue
from threading import Event, Thread, get_ident
from time import monotonic
from typing import Callable

WAIT_CAPACITY = 16
WAIT_SECONDS = 60.0
SHUTDOWN_SECONDS = 5.0
DIAGNOSTIC_LIMIT = 256


class Channel(str, Enum):
    SPEECH = "speech"
    TONE = "tone"


class Status(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    SUPPRESSED = "suppressed"
    SATURATED = "saturated"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    UNCERTAIN = "uncertain"


def _text(value: str, name: str, *, empty: bool = False) -> None:
    if type(value) is not str or (not empty and not value):
        raise ValueError(f"invalid {name}")


def _integer(value: int, name: str, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"invalid {name}")


def _time(value: float) -> None:
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError("invalid monotonic timestamp")


@dataclass(frozen=True, slots=True)
class RequestId:
    session: str
    sequence: int
    channel: Channel
    ordinal: int

    def __post_init__(self) -> None:
        _text(self.session, "session")
        _integer(self.sequence, "sequence", 1)
        _integer(self.ordinal, "ordinal")
        if type(self.channel) is not Channel:
            raise ValueError("invalid channel")


@dataclass(frozen=True, slots=True)
class AudioStep:
    channel: Channel
    text: str = ""
    rate: int = 0
    suppression: str = ""

    def __post_init__(self) -> None:
        if type(self.channel) is not Channel:
            raise ValueError("invalid channel")
        _text(self.text, "speech text", empty=True)
        _text(self.suppression, "suppression", empty=True)
        if type(self.rate) is not int or not -100 <= self.rate <= 100:
            raise ValueError("invalid rate")
        if self.channel is Channel.SPEECH and not self.text:
            raise ValueError("speech requires text")
        if self.channel is Channel.TONE and (self.text or self.rate):
            raise ValueError("tone is a fixed payload")

    @property
    def timeout(self) -> float:
        return 45.0 if self.channel is Channel.SPEECH else 20.0


@dataclass(frozen=True, slots=True)
class AudioEvent:
    session: str
    sequence: int
    origin: str
    kind: str
    title: str
    body: str
    urgency: str
    config_revision: int
    snapshot_generation: int
    admitted_at: float
    steps: tuple[AudioStep, ...]
    official_key: str = ""
    kp_episode: int | None = None
    kp_class: int | None = None

    def __post_init__(self) -> None:
        for name in ("session", "kind", "title"):
            _text(getattr(self, name), name)
        _text(self.body, "body", empty=True)
        _text(self.official_key, "official key", empty=True)
        if type(self.origin) is not str or self.origin not in ("production", "manual"):
            raise ValueError("invalid origin")
        if type(self.urgency) is not str or self.urgency not in ("low", "normal", "critical"):
            raise ValueError("invalid urgency")
        for name in ("sequence", "config_revision", "snapshot_generation"):
            _integer(getattr(self, name), name, 1 if name == "sequence" else 0)
        _time(self.admitted_at)
        if self.kp_episode is not None:
            _integer(self.kp_episode, "episode")
        if self.kp_class is not None:
            _integer(self.kp_class, "Kp class")
            if self.kp_class > 9:
                raise ValueError("invalid Kp class")
        if type(self.steps) is not tuple or not 1 <= len(self.steps) <= 2:
            raise ValueError("one or two immutable steps required")
        if any(type(step) is not AudioStep for step in self.steps):
            raise ValueError("invalid step")
        if len(self.steps) == 2 and tuple(s.channel for s in self.steps) != (
            Channel.SPEECH, Channel.TONE,
        ):
            raise ValueError("speech must precede tone")
        if self.origin == "manual" and len(self.steps) != 1:
            raise ValueError("manual test selects one channel")

    @property
    def deadline(self) -> float:
        return self.admitted_at + WAIT_SECONDS

    def request(self, ordinal: int) -> AudioRequest:
        step = self.steps[ordinal]
        return AudioRequest(RequestId(self.session, self.sequence, step.channel, ordinal),
                            self, step)


@dataclass(frozen=True, slots=True)
class AudioRequest:
    identity: RequestId
    event: AudioEvent
    step: AudioStep

    def __post_init__(self) -> None:
        if (type(self.identity) is not RequestId or type(self.event) is not AudioEvent
                or type(self.step) is not AudioStep):
            raise ValueError("invalid request")
        ident = self.identity
        if (ident.session != self.event.session or ident.sequence != self.event.sequence
                or ident.channel is not self.step.channel
                or ident.ordinal >= len(self.event.steps)
                or self.event.steps[ident.ordinal] != self.step):
            raise ValueError("inconsistent request identity")


@dataclass(frozen=True, slots=True)
class Outcome:
    """Executor assertion: retired means no remaining request-owned playback."""
    status: Status
    retired: bool
    diagnostic: str = ""

    def __post_init__(self) -> None:
        if type(self.status) is not Status or self.status not in (
            Status.COMPLETED, Status.FAILED, Status.CANCELLED, Status.UNCERTAIN,
        ):
            raise ValueError("invalid execution status")
        if type(self.retired) is not bool:
            raise ValueError("invalid retirement evidence")
        _text(self.diagnostic, "diagnostic", empty=True)
        if len(self.diagnostic) > DIAGNOSTIC_LIMIT:
            raise ValueError("diagnostic too long")
        if self.status is Status.UNCERTAIN and self.retired:
            raise ValueError("uncertain retirement cannot be confirmed")


@dataclass(frozen=True, slots=True)
class Result:
    identity: RequestId
    status: Status
    admitted_at: float
    started_at: float | None
    finished_at: float
    retired: bool
    diagnostic: str = ""

    def __post_init__(self) -> None:
        if type(self.identity) is not RequestId or type(self.status) is not Status:
            raise ValueError("invalid result")
        _time(self.admitted_at)
        _time(self.finished_at)
        if self.started_at is not None:
            _time(self.started_at)
            if not self.admitted_at <= self.started_at <= self.finished_at:
                raise ValueError("invalid execution timing")
        if self.finished_at < self.admitted_at or type(self.retired) is not bool:
            raise ValueError("invalid result timing or retirement")
        _text(self.diagnostic, "diagnostic", empty=True)
        if len(self.diagnostic) > DIAGNOSTIC_LIMIT:
            raise ValueError("diagnostic too long")
        if self.retired == (self.status is Status.UNCERTAIN):
            raise ValueError("inconsistent terminal retirement")


@dataclass(frozen=True, slots=True)
class Admission:
    accepted: bool
    results: tuple[Result, ...] = ()


@dataclass(frozen=True, slots=True)
class _Job:
    request: AudioRequest
    cancel: Event  # deliberate synchronization primitive, not policy state
    deadline: float


Executor = Callable[[AudioRequest, Event, float], Outcome]
Authorizer = Callable[[AudioRequest], str | None]


class AudioDispatcher:
    """Single-owner bounded event queue and a single isolated executor thread.

    Only the owner calls public methods; it supplies per-step authorization
    immediately before handing off a job. The injected executor receives no
    owner callback. Results are pulled, not pushed. Quarantine is sticky for
    this instance; recovery needs a separately qualified retirement boundary.
    """

    def __init__(self, session: str, executor: Executor, *,
                 clock: Callable[[], float] = monotonic) -> None:
        _text(session, "session")
        self._session = session
        self._owner = get_ident()
        self._executor = executor
        self._clock = clock
        self._waiting: deque[AudioEvent] = deque()
        self._current: AudioEvent | None = None
        self._ordinal = 0
        self._active: _Job | None = None
        self._sequence = 0
        self._jobs: Queue[_Job | None] = Queue(maxsize=1)
        self._results: Queue[Result] = Queue(maxsize=1)
        self._worker: Thread | None = None
        self._stop = Event()
        self._closing = False
        self._shutdown_deadline: float | None = None
        self._shutdown_overrun = False
        self._quarantined = False
        self._high_water = 0
        self._retired_steps: set[RequestId] = set()

    def _check_owner(self) -> None:
        if get_ident() != self._owner:
            raise RuntimeError("dispatcher owner context required")

    @property
    def waiting_count(self) -> int:
        self._check_owner()
        return len(self._waiting)

    @property
    def high_water(self) -> int:
        self._check_owner()
        return self._high_water

    @property
    def active_id(self) -> RequestId | None:
        self._check_owner()
        return self._active.request.identity if self._active else None

    @property
    def quarantined(self) -> bool:
        self._check_owner()
        return self._quarantined

    @property
    def worker_alive(self) -> bool:
        self._check_owner()
        return self._worker is not None and self._worker.is_alive()

    @property
    def shutdown_complete(self) -> bool:
        self._check_owner()
        return (self._closing and not self._quarantined and self._active is None
                and not self.worker_alive)

    @property
    def shutdown_deadline_reached(self) -> bool:
        self._check_owner()
        return (self._shutdown_deadline is not None
                and self._clock() >= self._shutdown_deadline)

    @property
    def shutdown_overrun(self) -> bool:
        """Whether deadline compliance failed or could not be established."""
        self._check_owner()
        return self._shutdown_overrun

    def _terminal(self, request: AudioRequest, status: Status, reason: str,
                  *, started_at: float | None = None) -> Result:
        return Result(request.identity, status, request.event.admitted_at,
                      started_at, self._clock(), status is not Status.UNCERTAIN,
                      reason[:DIAGNOSTIC_LIMIT])

    def _remaining(self, event: AudioEvent, first: int, status: Status,
                   reason: str) -> tuple[Result, ...]:
        results = []
        for i in range(first, len(event.steps)):
            request = event.request(i)
            if request.identity in self._retired_steps:
                self._retired_steps.remove(request.identity)
            else:
                results.append(self._terminal(request, status, reason))
        return tuple(results)

    def submit(self, event: AudioEvent) -> Admission:
        self._check_owner()
        if type(event) is not AudioEvent or event.session != self._session:
            raise ValueError("foreign or invalid event")
        if event.sequence <= self._sequence:
            raise ValueError("duplicate or nonmonotonic event sequence")
        if event.admitted_at > self._clock():
            raise ValueError("future admission time")
        self._sequence = event.sequence  # rejected IDs also cannot be reused
        requests = tuple(event.request(i) for i in range(len(event.steps)))
        suppressed = tuple(
            self._terminal(r, Status.SUPPRESSED, r.step.suppression)
            for r in requests if r.step.suppression)
        if len(suppressed) == len(requests):
            return Admission(False, suppressed)
        if self._closing or self._quarantined:
            status, reason = Status.CANCELLED, "audio lane not admitting"
        elif self._clock() >= event.deadline:
            status, reason = Status.EXPIRED, "queue deadline reached"
        elif len(self._waiting) >= WAIT_CAPACITY:
            status, reason = Status.SATURATED, "audio queue full"
        else:
            self._waiting.append(event)
            self._retired_steps.update(r.identity for r in suppressed)
            self._high_water = max(self._high_water, len(self._waiting))
            return Admission(True, suppressed)
        return Admission(False, tuple(
            self._terminal(r, Status.SUPPRESSED, r.step.suppression)
            if r.step.suppression else self._terminal(r, status, reason)
            for r in requests))

    def _worker_loop(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            request = job.request
            started = self._clock()
            execution_started = None
            try:
                if job.cancel.is_set():
                    outcome = Outcome(Status.CANCELLED, True, "cancelled before execution")
                elif started >= request.event.deadline:
                    self._results.put_nowait(Result(
                        request.identity, Status.EXPIRED, request.event.admitted_at,
                        None, started, True, "queue deadline before execution"))
                    if self._stop.is_set():
                        return
                    continue
                elif started >= job.deadline:
                    outcome = Outcome(Status.FAILED, True, "execution deadline before start")
                else:
                    execution_started = started
                    outcome = self._executor(request, job.cancel, job.deadline)
                    if type(outcome) is not Outcome:
                        raise TypeError("invalid executor outcome")
            except BaseException as exc:
                # External exposure cannot be inferred from an exception.
                outcome = Outcome(Status.UNCERTAIN, False,
                                  f"executor raised {type(exc).__name__}"[:DIAGNOSTIC_LIMIT])
            status = outcome.status if outcome.retired else Status.UNCERTAIN
            finished = self._clock()
            diagnostic = outcome.diagnostic
            if status is Status.COMPLETED and finished >= job.deadline:
                status, diagnostic = Status.FAILED, "execution deadline exceeded; retired"
            result = Result(request.identity, status, request.event.admitted_at,
                            execution_started, finished, outcome.retired, diagnostic)
            self._results.put_nowait(result)  # one job until owner consumes result
            if self._stop.is_set():
                return

    def _start(self, request: AudioRequest) -> None:
        job = _Job(request, Event(), self._clock() + request.step.timeout)
        if self._worker is None:
            self._worker = Thread(target=self._worker_loop, name="kpa-audio", daemon=True)
            self._worker.start()
        self._active = job
        self._jobs.put_nowait(job)

    def _stop_worker(self) -> None:
        self._stop.set()
        # If a job is queued, stop flag + cancel prevent further execution.
        # If worker is waiting, sentinel wakes it. Never wait on a join.
        try:
            self._jobs.put_nowait(None)
        except Full:
            pass

    def _retire_waiting(self, reason: str) -> list[Result]:
        results: list[Result] = []
        if self._current is not None:
            first = self._ordinal + (1 if self._active is not None else 0)
            results.extend(self._remaining(self._current, first, Status.CANCELLED, reason))
            if self._active is None:
                self._current = None
            else:
                # Keep active identity but mark all later steps retired.
                self._ordinal = len(self._current.steps) - 1
        while self._waiting:
            results.extend(self._remaining(self._waiting.popleft(), 0,
                                           Status.CANCELLED, reason))
        return results

    def _quarantine(self, reason: str) -> list[Result]:
        self._quarantined = True
        results = self._retire_waiting(reason)
        self._stop_worker()
        return results

    def _accept_result(self, result: Result) -> list[Result]:
        self._check_owner()
        if self._active is None or result.identity != self._active.request.identity:
            return []  # wrong session, stale, unknown or duplicate
        if self._shutdown_deadline is not None and result.finished_at >= self._shutdown_deadline:
            self._shutdown_overrun = True
            if result.retired:
                result = replace(result, status=Status.FAILED,
                                 diagnostic="shutdown deadline exceeded; retired")
        self._active = None
        self._ordinal += 1
        results = [result]
        if result.status is Status.UNCERTAIN:
            results.extend(self._quarantine("prior audio retirement uncertain"))
        if self._current is not None and self._ordinal >= len(self._current.steps):
            self._current = None
        return results

    def _timeout_active(self, reason: str) -> list[Result]:
        assert self._active is not None
        job = self._active
        job.cancel.set()
        # Without a worker result, actual start time is unknown.
        result = self._terminal(job.request, Status.UNCERTAIN, reason)
        return self._accept_result(result)

    def advance(self, authorize: Authorizer) -> tuple[Result, ...]:
        """Nonblocking owner pump; authorize is a nonblocking, nonreentrant
        policy query invoked only on the owner. Clock must be thread-safe.
        """
        self._check_owner()
        results: list[Result] = []
        try:
            result = self._results.get_nowait()
        except Empty:
            pass
        else:
            results.extend(self._accept_result(result))
        if self._active is not None:
            deadline = self._active.deadline
            if self._shutdown_deadline is not None:
                deadline = min(deadline, self._shutdown_deadline)
            if self._clock() >= deadline:
                results.extend(self._timeout_active("execution or shutdown deadline; retirement unknown"))
        if self.shutdown_deadline_reached and not self.shutdown_complete:
            self._shutdown_overrun = True
        if self._active is not None or self._closing or self._quarantined:
            return tuple(results)
        # At most the bounded queue can be examined in one owner turn.
        while self._current is not None or self._waiting:
            if self._current is None:
                self._current = self._waiting.popleft()
                self._ordinal = 0
            event = self._current
            request = event.request(self._ordinal)
            if request.identity in self._retired_steps:
                self._retired_steps.remove(request.identity)
                self._ordinal += 1
                if self._ordinal >= len(event.steps):
                    self._current = None
                continue
            if request.step.suppression:
                status, reason = Status.SUPPRESSED, request.step.suppression
            elif self._clock() >= event.deadline:
                status, reason = Status.EXPIRED, "queue deadline reached"
            else:
                try:
                    reason = authorize(request)
                    if reason is not None and type(reason) is not str:
                        raise TypeError("invalid authorization result")
                except Exception as exc:
                    status, reason = Status.FAILED, f"authorization raised {type(exc).__name__}"
                else:
                    if reason is None:
                        if self._clock() >= event.deadline:
                            status, reason = Status.EXPIRED, "queue deadline after authorization"
                        else:
                            try:
                                self._start(request)
                            except RuntimeError as exc:
                                # Thread.start failure is pre-execution.
                                self._worker = None
                                status, reason = Status.FAILED, f"worker start failed: {type(exc).__name__}"
                            else:
                                return tuple(results)
                    else:
                        status = Status.SUPPRESSED
            results.append(self._terminal(request, status, reason))
            self._ordinal += 1
            if self._ordinal >= len(event.steps):
                self._current = None
        return tuple(results)

    def retire_pending(self, predicate: Callable[[AudioRequest], bool],
                       reason: str) -> tuple[Result, ...]:
        """Owner control transition; invalidate matching unstarted steps once.

        The predicate must be side-effect free and must not reenter this
        dispatcher. Active playback is not interrupted by policy changes.
        """
        self._check_owner()
        _text(reason, "retirement reason")
        candidates = []
        if self._current is not None:
            first = self._ordinal + (1 if self._active is not None else 0)
            candidates.extend(self._current.request(i)
                              for i in range(first, len(self._current.steps)))
        for event in self._waiting:
            candidates.extend(event.request(i) for i in range(len(event.steps)))
        selected = [r for r in candidates
                    if r.identity not in self._retired_steps and predicate(r)]
        results = tuple(self._terminal(r, Status.CANCELLED, reason) for r in selected)
        self._retired_steps.update(r.identity for r in selected)
        retained = deque()
        for event in self._waiting:
            ids = tuple(event.request(i).identity for i in range(len(event.steps)))
            if all(ident in self._retired_steps for ident in ids):
                self._retired_steps.difference_update(ids)
            else:
                retained.append(event)
        self._waiting = retained
        return results

    def begin_shutdown(self) -> tuple[Result, ...]:
        """Retire queued work and signal active cancellation; never join."""
        self._check_owner()
        if self._closing:
            return ()
        self._closing = True
        self._shutdown_deadline = self._clock() + SHUTDOWN_SECONDS
        results = self._retire_waiting("shutdown")
        if self._active is not None:
            self._active.cancel.set()
        self._stop_worker()
        return tuple(results)
