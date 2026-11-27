"""KPA-04B asynchronous notification execution foundation.

No alert policy, authoritative slot adoption, signal reconciliation or state
persistence. Those are KPA-04C/05 responsibilities. Results here report wire
evidence only; even COMPLETED is not authority to adopt an ID.

The creating context must pump advance() regularly, including during shutdown.
The injected driver must start nonblocking operations and invoke its completion
on that same context. One unresolved driver call fences all further calls.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from math import ceil, isfinite
import re
from threading import get_ident
from time import monotonic
from typing import Callable

from .notification_ownership import BusBinding
from .notification_transport import APP_NAME, DBUS_PATH, DBUS_SERVICE, INTERFACE, PATH, SERVICE

WAIT_CAPACITY = 16
WAIT_SECONDS = 60.0
CALL_SECONDS = 5.0
TRANSACTION_SECONDS = 20.0
SHUTDOWN_SECONDS = 5.0
DIAGNOSTIC_LIMIT = 256
UINT32_MAX = (1 << 32) - 1


class Operation(str, Enum):
    PUBLISH = "publish"
    CLOSE = "close"


class Stage(str, Enum):
    CONNECT = "connect"
    OWNER_BEFORE = "owner_before"
    MUTATE = "mutate"
    OWNER_AFTER = "owner_after"


class Status(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    SUPPRESSED = "suppressed"
    SATURATED = "saturated"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    UNCERTAIN = "uncertain"


class Exposure(str, Enum):
    NOT_SENT = "not_sent"
    POSSIBLY_SENT = "possibly_sent"
    REPLY_RECEIVED = "reply_received"


class ReplyKind(str, Enum):
    OK = "ok"
    NO_OWNER = "no_owner"
    ERROR = "error"


def _string(value, name, empty=False):
    if type(value) is not str or (not empty and not value):
        raise ValueError(f"invalid {name}")


def _int(value, name, low=0, high=None):
    if type(value) is not int or value < low or (high is not None and value > high):
        raise ValueError(f"invalid {name}")


def _time(value):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError("invalid monotonic timestamp")


def _owner(value):
    return (type(value) is str and len(value) <= 255
            and re.fullmatch(r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", value) is not None)


@dataclass(frozen=True, slots=True)
class TransactionId:
    session: str
    sequence: int
    ordinal: int = 0

    def __post_init__(self):
        _string(self.session, "session")
        _int(self.sequence, "sequence", 1)
        _int(self.ordinal, "ordinal")


@dataclass(frozen=True, slots=True)
class NotificationRequest:
    identity: TransactionId
    operation: Operation
    origin: str
    kind: str
    admitted_at: float
    config_revision: int
    snapshot_generation: int
    title: str = ""
    body: str = ""
    urgency: str = "normal"
    official_key: str = ""
    episode: int | None = None
    kp_class: int | None = None
    expected_owner: str | None = None
    owner_epoch: int | None = None
    slot_generation: int | None = None
    notification_id: int = 0
    suppression: str = ""
    icon: str = "weather-severe-alert"
    expire_timeout_ms: int = -1
    suppress_sound: bool = False
    cleanup_deadline: float | None = None
    cleanup_origin: TransactionId | None = None

    def __post_init__(self):
        if type(self.identity) is not TransactionId or type(self.operation) is not Operation:
            raise ValueError("invalid request identity or operation")
        for name in ("origin", "kind", "icon"):
            _string(getattr(self, name), name)
        if self.origin not in ("production", "manual", "control"):
            raise ValueError("invalid origin")
        for name in ("title", "body", "official_key", "suppression"):
            _string(getattr(self, name), name, True)
        if type(self.urgency) is not str or self.urgency not in ("low", "normal", "critical"):
            raise ValueError("invalid urgency")
        _time(self.admitted_at)
        for name in ("config_revision", "snapshot_generation"):
            _int(getattr(self, name), name)
        for name in ("episode", "owner_epoch", "slot_generation"):
            value = getattr(self, name)
            if value is not None:
                _int(value, name)
        if self.kp_class is not None:
            _int(self.kp_class, "Kp class", 0, 9)
        if self.expected_owner is not None and not _owner(self.expected_owner):
            raise ValueError("invalid expected owner")
        _int(self.notification_id, "notification ID", 0, UINT32_MAX)
        _int(self.expire_timeout_ms, "expiration", -(1 << 31), (1 << 31) - 1)
        if type(self.suppress_sound) is not bool:
            raise ValueError("invalid sound hint")
        if self.notification_id and (
            self.expected_owner is None or self.owner_epoch is None
            or self.slot_generation is None
        ):
            raise ValueError("existing ID needs explicit owner and slot evidence")
        if self.operation is Operation.CLOSE:
            if not self.notification_id or self.origin != "control":
                raise ValueError("close requires control origin and bound ID")
        elif not self.title or self.origin == "control":
            raise ValueError("publish requires title and non-control origin")
        if self.origin == "manual" and self.notification_id:
            raise ValueError("manual test cannot replace a slot")

        if self.cleanup_deadline is not None:
            _time(self.cleanup_deadline)
            if (self.operation is not Operation.CLOSE or self.origin != "control"
                    or self.kind != "kp_cleanup" or not self.admitted_at < self.cleanup_deadline
                    <= self.admitted_at + TRANSACTION_SECONDS
                    or type(self.cleanup_origin) is not TransactionId
                    or self.cleanup_origin.session != self.identity.session
                    or (self.cleanup_origin.sequence, self.cleanup_origin.ordinal)
                    >= (self.identity.sequence, self.identity.ordinal)):
                raise ValueError("invalid cleanup deadline")
        elif self.kind == "kp_cleanup" or self.cleanup_origin is not None:
            raise ValueError("cleanup requires shared deadline and origin")

    @property
    def queue_deadline(self):
        return (self.cleanup_deadline if self.cleanup_deadline is not None
                else self.admitted_at + WAIT_SECONDS)


@dataclass(frozen=True, slots=True)
class WireReply:
    kind: ReplyKind
    value: str | int | None = None
    diagnostic: str = ""

    def __post_init__(self):
        if type(self.kind) is not ReplyKind or type(self.value) not in (str, int, type(None)):
            raise ValueError("invalid wire reply")
        _string(self.diagnostic, "diagnostic", True)
        if len(self.diagnostic) > DIAGNOSTIC_LIMIT:
            raise ValueError("diagnostic too long")
        if self.kind is not ReplyKind.OK and self.value is not None:
            raise ValueError("error reply cannot contain success data")


@dataclass(frozen=True, slots=True)
class WireStamp:
    """Local ingress order, not a D-Bus wire serial or delivery proof."""
    binding: BusBinding
    sequence: int

    def __post_init__(self):
        if type(self.binding) is not BusBinding:
            raise ValueError("invalid wire binding")
        _int(self.sequence, "wire sequence", 1)


@dataclass(frozen=True, slots=True)
class BoundMutation:
    identity: TransactionId
    owner: str
    submitted: WireStamp
    received: WireStamp | None = None
    reply: WireReply | None = None

    def __post_init__(self):
        if (type(self.identity) is not TransactionId or not _owner(self.owner)
                or type(self.submitted) is not WireStamp
                or self.identity.session != self.submitted.binding.session):
            raise ValueError("invalid mutation provenance")
        if self.received is not None and (
            type(self.received) is not WireStamp
            or self.received.binding != self.submitted.binding
            or self.received.sequence <= self.submitted.sequence
        ):
            raise ValueError("invalid mutation callback provenance")
        if (self.reply is None) != (self.received is None):
            raise ValueError("reply requires original-binding callback evidence")
        if self.reply is not None and type(self.reply) is not WireReply:
            raise ValueError("invalid mutation reply")


@dataclass(frozen=True, slots=True)
class TransactionResult:
    identity: TransactionId
    operation: Operation
    status: Status
    exposure: Exposure
    admitted_at: float
    started_at: float | None
    finished_at: float
    owner_before: str | None = None
    owner_after: str | None = None
    requested_id: int = 0
    returned_id: int | None = None
    owner_epoch: int | None = None
    slot_generation: int | None = None
    diagnostic: str = ""
    terminal_stage: Stage | None = None
    reply_kind: ReplyKind | None = None

    def __post_init__(self):
        for name, cls in (("identity", TransactionId), ("operation", Operation),
                          ("status", Status), ("exposure", Exposure)):
            if type(getattr(self, name)) is not cls:
                raise ValueError(f"invalid {name}")
        _time(self.admitted_at)
        _time(self.finished_at)
        if self.finished_at < self.admitted_at:
            raise ValueError("invalid finish timestamp")
        if self.started_at is not None:
            _time(self.started_at)
            if not self.admitted_at <= self.started_at <= self.finished_at:
                raise ValueError("invalid start timestamp")
        for name in ("owner_before", "owner_after"):
            value = getattr(self, name)
            if value is not None and not _owner(value):
                raise ValueError(f"invalid {name}")
        _int(self.requested_id, "requested ID", 0, UINT32_MAX)
        if self.returned_id is not None:
            _int(self.returned_id, "returned ID", 1, UINT32_MAX)
        for name in ("owner_epoch", "slot_generation"):
            value = getattr(self, name)
            if value is not None:
                _int(value, name)
        _string(self.diagnostic, "diagnostic", True)
        if len(self.diagnostic) > DIAGNOSTIC_LIMIT:
            raise ValueError("diagnostic too long")
        if self.terminal_stage is not None and type(self.terminal_stage) is not Stage:
            raise ValueError("invalid terminal stage")
        if self.reply_kind is not None and (
            type(self.reply_kind) is not ReplyKind or self.terminal_stage is None
        ):
            raise ValueError("invalid reply kind")
        if self.returned_id is not None and (
            self.operation is not Operation.PUBLISH
            or self.exposure is not Exposure.REPLY_RECEIVED
        ):
            raise ValueError("invalid returned ID evidence")
        if self.status is Status.COMPLETED and (
            self.exposure is not Exposure.REPLY_RECEIVED
            or self.owner_before is None or self.owner_before != self.owner_after
            or (self.operation is Operation.PUBLISH and (
                self.returned_id is None
                or (self.requested_id and self.returned_id != self.requested_id)
            ))
            or (self.operation is Operation.CLOSE and (
                not self.requested_id or self.returned_id is not None
            ))
            or self.terminal_stage is not Stage.OWNER_AFTER
            or self.reply_kind is not ReplyKind.OK
        ):
            raise ValueError("completion requires matched wire evidence")
        if self.status is Status.UNCERTAIN and self.exposure is Exposure.NOT_SENT:
            raise ValueError("uncertainty requires possible submission")
        if self.exposure is not Exposure.NOT_SENT and self.status not in (
            Status.COMPLETED, Status.UNCERTAIN,
        ):
            raise ValueError("post-send failure must be uncertain")


@dataclass(frozen=True, slots=True)
class Admission:
    accepted: bool
    result: TransactionResult | None = None

    def __post_init__(self):
        if type(self.accepted) is not bool or (
            self.accepted and self.result is not None
        ) or (not self.accepted and type(self.result) is not TransactionResult):
            raise ValueError("invalid admission")


@dataclass(frozen=True, slots=True)
class RetiredReply:
    """Late wire evidence for cleanup analysis only, never a terminal result."""
    identity: TransactionId
    stage: Stage
    owner: str | None
    reply: WireReply
    received_at: float

    def __post_init__(self):
        if (type(self.identity) is not TransactionId or type(self.stage) is not Stage
                or type(self.reply) is not WireReply):
            raise ValueError("invalid retired reply")
        if self.owner is not None and not _owner(self.owner):
            raise ValueError("invalid retired owner")
        _time(self.received_at)


@dataclass(frozen=True, slots=True)
class Advance:
    results: tuple[TransactionResult, ...] = ()
    retired: RetiredReply | None = None

    def __post_init__(self):
        if type(self.results) is not tuple or any(
            type(result) is not TransactionResult for result in self.results
        ):
            raise ValueError("invalid result batch")
        if self.retired is not None and type(self.retired) is not RetiredReply:
            raise ValueError("invalid retired evidence")


@dataclass(slots=True)
class _Active:
    request: NotificationRequest
    started: float
    deadline: float
    stage: Stage = Stage.CONNECT
    owner_before: str | None = None
    owner_after: str | None = None
    returned_id: int | None = None
    exposure: Exposure = Exposure.NOT_SENT
    reply_kind: ReplyKind | None = None


@dataclass(slots=True)
class _Flight:
    token: int
    identity: TransactionId
    stage: Stage
    owner: str | None
    deadline: float
    cancel: Callable[[], None] | None = None
    reply: WireReply | None = None
    received_at: float | None = None
    retired: bool = False


class GioAsyncDriver:
    """Thin Gio adapter, no synchronous calls, no signal/slot ownership.

    Construct on the owner context. Every operation allocates a cancellable.
    bus_get returns a shared connection; never close that connection here.
    The transaction controller ensures a single unresolved callback at a time.
    """

    def __init__(self, gio=None, glib=None, *, connection=None):
        if gio is None or glib is None:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
            gio = Gio if gio is None else gio
            glib = GLib if glib is None else glib
        self._gio = gio
        self._glib = glib
        self._connection = connection
        self._bound_connection = connection
        self._owner_thread = get_ident()

    def _check_owner(self):
        if get_ident() != self._owner_thread:
            raise RuntimeError("Gio adapter owner context required")

    @property
    def connection(self):
        """Owner-context connection identity; no acquisition or bus call."""
        self._check_owner()
        return self._connection

    def _error(self, exc, stage):
        # Only a typed remote NameHasNoOwner error proves absence; timeouts
        # or generic exceptions do not. No policy/epoch change in this layer.
        if stage in (Stage.OWNER_BEFORE, Stage.OWNER_AFTER):
            try:
                remote = self._gio.DBusError.get_remote_error(exc)
            except Exception:
                remote = None
            if remote == "org.freedesktop.DBus.Error.NameHasNoOwner":
                return WireReply(ReplyKind.NO_OWNER, diagnostic="service has no owner")
        return WireReply(ReplyKind.ERROR, diagnostic=f"{stage.value}: {type(exc).__name__}")

    def start(self, stage, request, owner, timeout_ms, done):
        self._check_owner()
        if type(stage) is not Stage or type(request) is not NotificationRequest:
            raise ValueError("invalid driver request")
        _int(timeout_ms, "timeout", 1, int(CALL_SECONDS * 1000))
        gio, glib = self._gio, self._glib
        cancellable = gio.Cancellable()
        called = False
        originating_connection = self._connection

        def finish(source, res, _data=None):
            nonlocal called
            self._check_owner()
            if called:
                return
            called = True
            try:
                if stage is Stage.CONNECT:
                    connection = gio.bus_get_finish(res)
                    if cancellable.is_cancelled():
                        reply = WireReply(ReplyKind.ERROR, diagnostic="connection acquisition cancelled")
                    else:
                        self._connection = connection
                        reply = WireReply(ReplyKind.OK)
                else:
                    if source is not originating_connection:
                        raise RuntimeError("callback connection mismatch")
                    variant = source.call_finish(res)
                    values = variant.unpack()
                    if stage in (Stage.OWNER_BEFORE, Stage.OWNER_AFTER):
                        value, = values
                    elif request.operation is Operation.PUBLISH:
                        value, = values
                    else:
                        if values != ():
                            raise ValueError("unexpected close reply")
                        value = None
                    reply = WireReply(ReplyKind.OK, value)
            except Exception as exc:
                reply = self._error(exc, stage)
            done(reply)

        if stage is Stage.CONNECT and self._bound_connection is not None:
            # The lifecycle adapter owns acquisition and subscription readiness.
            # Never reacquire or switch its already qualified connection.
            if self._bound_connection.is_closed():
                done(WireReply(ReplyKind.ERROR, diagnostic="bound connection closed"))
            else:
                done(WireReply(ReplyKind.OK))
        elif stage is Stage.CONNECT:
            self._connection = None
            gio.bus_get(gio.BusType.SESSION, cancellable, finish, None)
        else:
            if self._connection is None:
                raise RuntimeError("connection not acquired")
            if stage in (Stage.OWNER_BEFORE, Stage.OWNER_AFTER):
                dest, path, iface, method = DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE, "GetNameOwner"
                args = glib.Variant("(s)", (SERVICE,))
                reply_type = "(s)"
            else:
                if not _owner(owner):
                    raise ValueError("mutation requires unique owner")
                if request.expected_owner is not None and request.expected_owner != owner:
                    raise ValueError("mutation owner mismatch")
                dest, path, iface = owner, PATH, INTERFACE
                if request.operation is Operation.PUBLISH:
                    method = "Notify"
                    urgency = {"low": 0, "normal": 1, "critical": 2}[request.urgency]
                    hints = {"urgency": glib.Variant("y", urgency)}
                    if request.suppress_sound:
                        hints["suppress-sound"] = glib.Variant("b", True)
                    args = glib.Variant("(susssasa{sv}i)", (
                        APP_NAME, request.notification_id, request.icon, request.title,
                        request.body, [], hints, request.expire_timeout_ms,
                    ))
                    reply_type = "(u)"
                else:
                    method = "CloseNotification"
                    args = glib.Variant("(u)", (request.notification_id,))
                    reply_type = "()"
            self._connection.call(
                dest, path, iface, method, args, glib.VariantType.new(reply_type),
                gio.DBusCallFlags.NO_AUTO_START, timeout_ms, cancellable, finish, None,
            )
        return cancellable.cancel


class AsyncNotificationTransport:
    """Owner-pumped bounded transaction executor. No automatic retries.

    authorize(request, owner) must be a nonblocking, nonreentrant policy query
    returning None to permit a mutation, or a suppression reason. It is called
    immediately before MUTATE. The foundation cannot establish slot ownership;
    the caller must supply that evidence in KPA-04C, before live integration.
    """

    def __init__(self, session, driver, *, clock=monotonic):
        _string(session, "session")
        self._session = session
        self._driver = driver
        self._clock = clock
        self._owner_thread = get_ident()
        self._waiting = deque()
        self._control = None
        self._active = None
        self._flight = None
        self._last_identity = (0, -1)
        self._token = 0
        self._closing = False
        self._shutdown_deadline = None
        self._shutdown_overrun = False
        self._high_water = 0
        bind = getattr(driver, "bind_executor", None)
        if bind is not None:
            bind(self)

    def _check_owner(self):
        if get_ident() != self._owner_thread:
            raise RuntimeError("notification owner context required")

    @property
    def waiting_count(self):
        self._check_owner()
        return len(self._waiting)

    @property
    def control_waiting(self):
        self._check_owner()
        return self._control is not None

    @property
    def recovery_idle(self):
        """No active/retired physical callback or pending control request."""
        self._check_owner()
        return (not self._closing and self._active is None
                and self._flight is None and self._control is None)

    @property
    def now(self):
        self._check_owner()
        return self._clock()

    @property
    def high_water(self):
        self._check_owner()
        return self._high_water

    @property
    def active_id(self):
        self._check_owner()
        return self._active.request.identity if self._active else None

    @property
    def draining(self):
        self._check_owner()
        return self._flight is not None and self._flight.retired

    @property
    def shutdown_complete(self):
        self._check_owner()
        # Callback retirement only; does not prove daemon popup retirement.
        return self._closing and self._active is None and self._flight is None

    @property
    def shutdown_overrun(self):
        self._check_owner()
        return self._shutdown_overrun

    def _result(self, request, status, diagnostic="", active=None):
        return TransactionResult(
            request.identity, request.operation, status,
            active.exposure if active else Exposure.NOT_SENT,
            request.admitted_at, active.started if active else None, self._clock(),
            active.owner_before if active else None, active.owner_after if active else None,
            request.notification_id, active.returned_id if active else None,
            request.owner_epoch, request.slot_generation, diagnostic[:DIAGNOSTIC_LIMIT],
            active.stage if active else None, active.reply_kind if active else None,
        )

    def submit(self, request):
        self._check_owner()
        if type(request) is not NotificationRequest or request.identity.session != self._session:
            raise ValueError("invalid or foreign request")
        key = (request.identity.sequence, request.identity.ordinal)
        if key <= self._last_identity:
            raise ValueError("duplicate or nonmonotonic request identity")
        if request.admitted_at > self._clock():
            raise ValueError("future admission")
        self._last_identity = key
        if request.suppression:
            status, reason = Status.SUPPRESSED, request.suppression
        elif self._closing:
            status, reason = Status.CANCELLED, "transport closing"
        elif self._clock() >= request.queue_deadline:
            status, reason = Status.EXPIRED, "queue deadline"
        elif request.cleanup_deadline is not None:
            if self._control is not None:
                status, reason = Status.SATURATED, "cleanup control position full"
            else:
                self._control = request
                return Admission(True)
        elif len(self._waiting) >= WAIT_CAPACITY:
            status, reason = Status.SATURATED, "notification queue full"
        else:
            self._waiting.append(request)
            self._high_water = max(self._high_water, len(self._waiting))
            return Admission(True)
        return Admission(False, self._result(request, status, reason))

    def _receive(self, token, reply):
        self._check_owner()
        flight = self._flight
        if flight is None or flight.token != token or flight.reply is not None:
            return
        if type(reply) is not WireReply:
            reply = WireReply(ReplyKind.ERROR, diagnostic="invalid driver reply")
        flight.reply = reply
        flight.received_at = self._clock()

    def _finish(self, status, reason=""):
        active = self._active
        assert active is not None
        if active.exposure is not Exposure.NOT_SENT and status is not Status.COMPLETED:
            status = Status.UNCERTAIN
        result = self._result(active.request, status, reason, active)
        self._active = None
        return result

    def _retire_flight(self):
        flight = self._flight
        if flight is None or flight.retired:
            return
        flight.retired = True  # invalidate before cancellation, which may callback
        if flight.reply is None and flight.cancel is not None:
            try:
                flight.cancel()
            except Exception:
                # A failed cancellation is not evidence that the call retired.
                pass

    def cancel_active(self, reason="cancelled"):
        self._check_owner()
        _string(reason, "reason")
        if self._active is None:
            return None
        self._retire_flight()
        return self._finish(Status.CANCELLED, reason)

    def retire_pending(self, predicate, reason):
        """Control transition; predicate must be nonblocking and nonreentrant."""
        self._check_owner()
        _string(reason, "reason")
        selected = tuple(r for r in self._waiting if predicate(r))
        if self._control is not None and predicate(self._control):
            selected += (self._control,)
            self._control = None
        ids = {r.identity for r in selected}
        self._waiting = deque(r for r in self._waiting if r.identity not in ids)
        return tuple(self._result(r, Status.CANCELLED, reason) for r in selected)

    def begin_shutdown(self, *, deadline=None):
        self._check_owner()
        limit = self._clock() + SHUTDOWN_SECONDS
        if deadline is not None:
            _time(deadline)
            limit = min(limit, deadline)
        if self._closing:
            self._shutdown_deadline = min(self._shutdown_deadline, limit)
            return ()
        self._closing = True
        self._shutdown_deadline = limit
        results = list(self.retire_pending(lambda _: True, "shutdown"))
        active = self.cancel_active("shutdown")
        if active is not None:
            results.append(active)
        return tuple(results)

    def _start_call(self, active):
        now = self._clock()
        remaining = active.deadline - now
        if remaining <= 0:
            return self._finish(Status.FAILED, "transaction deadline")
        budget = min(CALL_SECONDS, remaining)
        # Floor would be zero for sub-ms residuals; use ceiling but controller
        # enforces the exact monotonic deadline, not the rounded Gio timeout.
        timeout_ms = min(int(CALL_SECONDS * 1000), ceil(budget * 1000))
        self._token += 1
        token = self._token
        flight = _Flight(token, active.request.identity, active.stage,
                         active.owner_before, now + budget)
        self._flight = flight
        active.reply_kind = None
        if active.stage is Stage.MUTATE:
            # A start exception can occur after submission; never infer no send.
            active.exposure = Exposure.POSSIBLY_SENT
        try:
            cancel = self._driver.start(
                active.stage, active.request, active.owner_before, timeout_ms,
                lambda reply: self._receive(token, reply),
            )
            if not callable(cancel):
                raise TypeError("driver must return cancellation handle")
            flight.cancel = cancel
        except Exception as exc:
            # Driver may have scheduled a callback before raising. Keep fence
            # until that callback drains; no implicit second physical call.
            self._retire_flight()
            return self._finish(Status.FAILED, f"driver start: {type(exc).__name__}")
        return None

    def _apply_reply(self, flight):
        active = self._active
        assert active is not None and flight.reply is not None
        reply = flight.reply
        active.reply_kind = reply.kind
        if reply.kind is not ReplyKind.OK:
            reason = reply.diagnostic or reply.kind.value
            return self._finish(Status.FAILED, reason)
        stage = flight.stage
        if stage is Stage.CONNECT:
            if reply.value is not None:
                return self._finish(Status.FAILED, "invalid connect reply")
            active.stage = Stage.OWNER_BEFORE
        elif stage is Stage.OWNER_BEFORE:
            if not _owner(reply.value):
                return self._finish(Status.FAILED, "invalid unique owner")
            active.owner_before = reply.value
            expected = active.request.expected_owner
            if expected is not None and expected != reply.value:
                return self._finish(Status.FAILED, "owner mismatch before send")
            active.stage = Stage.MUTATE
        elif stage is Stage.MUTATE:
            if active.request.operation is Operation.PUBLISH:
                if type(reply.value) is not int or not 1 <= reply.value <= UINT32_MAX:
                    return self._finish(Status.FAILED, "invalid notification ID")
                active.returned_id = reply.value
                active.exposure = Exposure.REPLY_RECEIVED
                if active.request.notification_id and reply.value != active.request.notification_id:
                    return self._finish(Status.FAILED, "replacement ID mismatch")
            else:
                if reply.value is not None:
                    return self._finish(Status.FAILED, "invalid close reply")
                active.exposure = Exposure.REPLY_RECEIVED
            active.stage = Stage.OWNER_AFTER
        else:
            if not _owner(reply.value):
                return self._finish(Status.FAILED, "invalid post-send owner")
            active.owner_after = reply.value
            if active.owner_before != active.owner_after:
                return self._finish(Status.FAILED, "owner changed after send")
            if self._clock() >= active.deadline:
                return self._finish(Status.FAILED, "transaction deadline before result admission")
            return self._finish(Status.COMPLETED)
        # A successful intermediate reply is not a reply to the next stage.
        active.reply_kind = None
        return None

    def advance(self, authorize):
        """Owner pump. No blocking calls and at most one new wire call per turn."""
        self._check_owner()
        results = []
        retired = None
        now = self._clock()
        flight = self._flight
        if flight is not None:
            if flight.retired:
                if flight.reply is not None:
                    retired = RetiredReply(flight.identity, flight.stage, flight.owner,
                                           flight.reply, flight.received_at)
                    self._flight = None
            elif flight.reply is not None:
                self._flight = None
                if flight.received_at >= flight.deadline:
                    retired = RetiredReply(flight.identity, flight.stage, flight.owner,
                                           flight.reply, flight.received_at)
                    results.append(self._finish(Status.FAILED, "call deadline exceeded"))
                else:
                    result = self._apply_reply(flight)
                    if result is not None:
                        results.append(result)
            elif now >= flight.deadline:
                self._retire_flight()
                results.append(self._finish(Status.FAILED, "call deadline; callback unresolved"))
        if self._active is not None and now >= self._active.deadline:
            self._retire_flight()
            results.append(self._finish(Status.FAILED, "transaction deadline"))
        if self._closing:
            if now >= self._shutdown_deadline and (
                self._flight is not None or (
                    retired is not None and retired.received_at >= self._shutdown_deadline
                )
            ):
                self._shutdown_overrun = True
            return Advance(tuple(results), retired)
        # Even when a cancelled call fences the lane, expire waiting work.
        keep = deque()
        while self._waiting:
            request = self._waiting.popleft()
            if now >= request.queue_deadline:
                results.append(self._result(request, Status.EXPIRED, "queue deadline"))
            else:
                keep.append(request)
        self._waiting = keep
        if self._control is not None and now >= self._control.queue_deadline:
            results.append(self._result(self._control, Status.EXPIRED, "cleanup group deadline"))
            self._control = None
        if self._flight is not None:
            return Advance(tuple(results), retired)
        # A retired reply or terminal result is delivered before any new send.
        if retired is not None or results:
            return Advance(tuple(results), retired)
        if self._active is None and (self._control is not None or self._waiting):
            if self._control is not None:
                request, self._control = self._control, None
            else:
                request = self._waiting.popleft()
            deadline = now + TRANSACTION_SECONDS
            if request.cleanup_deadline is not None:
                deadline = min(deadline, request.cleanup_deadline)
            self._active = _Active(request, now, deadline)
        active = self._active
        if active is None:
            return Advance()
        if active.stage is Stage.MUTATE:
            if now >= active.request.queue_deadline:
                return Advance((self._finish(Status.EXPIRED, "queue deadline before send"),))
            try:
                reason = authorize(active.request, active.owner_before)
                if reason is not None:
                    _string(reason, "suppression reason")
            except Exception as exc:
                return Advance((self._finish(Status.FAILED, f"authorization: {type(exc).__name__}"),))
            if reason is not None:
                return Advance((self._finish(Status.SUPPRESSED, reason),))
            if self._clock() >= active.request.queue_deadline:
                return Advance((self._finish(Status.EXPIRED, "queue deadline after authorization"),))
        result = self._start_call(active)
        return Advance((result,) if result is not None else ())
