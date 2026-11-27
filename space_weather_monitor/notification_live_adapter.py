"""KPA-04D1: owner-context, privately connected Gio notification composition.

No application activation here. The caller supplies the explicit session-bus
address, qualified journal and regularly pumps on the same GLib context.
Connection retirement is not proof of notification/popup retirement.
"""
from __future__ import annotations

from math import ceil, isfinite
from threading import get_ident
from time import monotonic

from .notification_async_transport import CALL_SECONDS, SHUTDOWN_SECONDS, GioAsyncDriver
from .notification_ownership import BusBinding, NotificationOwnership, OwnerEvidence, OwnerStatus
from .notification_persistence import ExposureJournal, LoadStatus
from .notification_signal_ingress import (
    CloseEvidence, IngressFault, NotificationSignalIngress, SignalKind,
)
from .notification_state_transitions import NotificationStateTransitions
from .notification_transport import DBUS_PATH, DBUS_SERVICE, INTERFACE, PATH, SERVICE

STARTUP_SECONDS = 20.0
MATCH_RULES = {
    SignalKind.OWNER: (
        f"type='signal',sender='{DBUS_SERVICE}',path='{DBUS_PATH}',"
        f"interface='{DBUS_SERVICE}',member='NameOwnerChanged',arg0='{SERVICE}'"
    ),
    SignalKind.CLOSE: (
        f"type='signal',path='{PATH}',interface='{INTERFACE}',member='NotificationClosed'"
    ),
}


class NotificationLiveAdapter:
    """One private connection lifetime; never reacquire behind the ledger.

    Ordinary FIFO, suppression policy and application shutdown orchestration
    remain integration obligations. A ready adapter can submit one transaction
    at a time through the existing state-transition owner.
    """

    def __init__(self, journal, address, *, gio=None, glib=None, clock=monotonic,
                 on_outcome=None, authorize=None, on_terminal=None):
        if type(journal) is not ExposureJournal or journal.load_status is not LoadStatus.VALID:
            raise ValueError("qualified journal required")
        if type(address) is not str or not address:
            raise ValueError("explicit session-bus address required")
        if gio is None or glib is None:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
            gio = Gio if gio is None else gio
            glib = GLib if glib is None else glib
        self._gio, self._glib, self._clock = gio, glib, clock
        self._thread = get_ident()
        self._context = glib.MainContext.get_thread_default() or glib.MainContext.default()
        self._journal, self._address = journal, address
        self._on_outcome = on_outcome
        self._authorize = authorize
        self._on_terminal = on_terminal
        self._ledger = NotificationOwnership(journal.session)
        self._ingress = NotificationSignalIngress(self._ledger)
        self._binding = self._connection = self._transitions = None
        self._tickets = {}
        self._handles = {}
        self._attempted = []
        self._closed_handler = None
        self._lookup = None
        self._flight = None
        self._outstanding = set()
        self._acquisition_pending = False
        self._deadline = None
        self._retired = False
        self._phase = "new"
        self.diagnostic = ""
        self.overrun = False
        self.retirement_complete = False

    def _check(self):
        context = self._glib.MainContext
        if (get_ident() != self._thread or not self._context.is_owner()
                or (context.get_thread_default() or context.default()) != self._context):
            raise RuntimeError("original GLib owner context required")

    @property
    def ready(self):
        self._check()
        return self._phase == "ready" and self._ingress.subscriptions_ready

    @property
    def stopped(self):
        self._check()
        return self._phase == "stopped"

    @property
    def slot(self):
        self._check()
        return self._transitions.slot if self._transitions is not None else None

    @property
    def idle(self):
        self._check()
        return self.ready and self._transitions.idle

    @property
    def retirement_slot(self):
        self._check()
        return self._transitions.retirement_slot if self.ready else None

    def _report(self, outcomes):
        if self._on_outcome is not None:
            for outcome in outcomes:
                if outcome is not None:
                    self._on_outcome(outcome)

    def start(self):
        self._check()
        if self._phase != "new":
            raise RuntimeError("adapter is single-use")
        self._phase = "connect"
        self._deadline = self._clock() + STARTUP_SECONDS

    def _issue(self, launch, finish, accept, *, acquisition=False, removal=False):
        """At most one lifecycle call, with exact callback/deadline authority."""
        cancel = self._gio.Cancellable()
        token = object()
        deadline = min(self._deadline, self._clock() + CALL_SECONDS)
        self._flight = (token, cancel, deadline)
        self._outstanding.add(token)
        if acquisition:
            self._acquisition_pending = True

        def completed(source, result, _data=None):
            self._check()
            # Always finish the real operation once, even after cancellation.
            nonlocal finished
            if finished:
                return
            finished = True
            self._outstanding.discard(token)
            try:
                value, error = finish(source, result), None
            except Exception as exc:
                value, error = None, exc
            if acquisition:
                self._acquisition_pending = False
            if self._flight is None or self._flight[0] is not token:
                if acquisition and value is not None:
                    self._late_connection(value)
                return
            self._flight = None
            if self._clock() >= deadline:
                if acquisition and value is not None:
                    self._connection = value
                if removal:
                    self._note("match removal deadline")
                else:
                    self._fail("lifecycle call deadline")
                return
            try:
                accept(value, error)
            except Exception as exc:
                self._fail(f"lifecycle completion: {type(exc).__name__}")

        finished = False
        try:
            launch(cancel, completed, max(1, ceil((deadline - self._clock()) * 1000)))
        except Exception as exc:
            # A launch exception is not proof no asynchronous work was started.
            if removal:
                self._cancel_flight()
                self._note(f"match removal start: {type(exc).__name__}")
            elif self._phase == "close":
                self._cancel_flight()
                self.overrun = True
                self._note("private close start unconfirmed")
                self._best_effort_close(self._connection)
                self._finish_retirement()
            else:
                self._fail(f"lifecycle start: {type(exc).__name__}")

    def _cancel_flight(self):
        flight, self._flight = self._flight, None
        if flight is not None:
            try:
                flight[1].cancel()
            except Exception:
                self._note("lifecycle cancellation failed")

    def _note(self, detail):
        self.diagnostic = (self.diagnostic + "; " + detail if self.diagnostic else detail)[:256]

    def _fail(self, detail):
        self._note(detail)
        self.begin_shutdown()

    def _late_connection(self, connection):
        # A late acquisition grants no subscription/mutation authority.
        if self._phase == "drain" and self._connection is None:
            self._connection = connection
            connection.set_exit_on_close(False)
        else:
            self._best_effort_close(connection)

    def _best_effort_close(self, connection):
        try:
            connection.set_exit_on_close(False)
            if not connection.is_closed():
                def done(source, result, _data=None):
                    self._check()
                    try:
                        source.close_finish(result)
                    except Exception:
                        pass
                connection.close(None, done, None)
        except Exception:
            self._note("private connection close failed")

    def _connect(self):
        gio = self._gio
        flags = (gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                 | gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)

        def accept(connection, error):
            if error is not None:
                self._fail(f"bus acquisition: {type(error).__name__}")
                return
            self._connection = connection
            connection.set_exit_on_close(False)
            self._binding = BusBinding(self._journal.session, 1,
                                       connection.get_guid(), connection.get_unique_name())
            self._tickets = {t.kind: t for t in self._ingress.attach(self._binding, connection)}
            self._closed_handler = connection.connect("closed", self._connection_closed)
            self._phase = "match-owner"

        self._issue(
            lambda cancel, done, _ms: gio.DBusConnection.new_for_address(
                self._address, flags, None, cancel, done, None),
            lambda _source, result: gio.DBusConnection.new_for_address_finish(result),
            accept, acquisition=True,
        )

    def _connection_closed(self, connection, _remote, _error):
        self._check()
        if connection is self._connection and not self._retired:
            self._fail("notification connection closed")

    def _call(self, method, signature, values, reply_type, accept, *, removal=False):
        connection = self._connection
        gio, glib = self._gio, self._glib

        def finish(source, result):
            if source is not connection:
                raise RuntimeError("lifecycle callback connection mismatch")
            reply = source.call_finish(result)
            if reply.get_type_string() != reply_type:
                raise ValueError("lifecycle reply signature")
            return reply.unpack()

        self._issue(
            lambda cancel, done, ms: connection.call(
                DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE, method,
                glib.Variant(signature, values), glib.VariantType.new(reply_type),
                gio.DBusCallFlags.NO_AUTO_START, ms, cancel, done, None),
            finish, accept, removal=removal,
        )

    def _match(self, kind):
        connection, ticket = self._connection, self._tickets[kind]
        if kind is SignalKind.OWNER:
            sender, iface, member, path, arg0 = (
                DBUS_SERVICE, DBUS_SERVICE, "NameOwnerChanged", DBUS_PATH, SERVICE)
        else:
            sender, iface, member, path, arg0 = None, INTERFACE, "NotificationClosed", PATH, None

        def signal(source, sender_name, object_path, interface, name, params, _data=None):
            self._check()
            if self._retired or source is not connection or source is not self._connection:
                return
            handler = (self._ingress.owner_changed if kind is SignalKind.OWNER
                       else self._ingress.notification_closed)
            evidence = handler(ticket, source, sender_name, object_path, interface, name, params)
            if evidence is not None and self._transitions is not None:
                if type(evidence) is CloseEvidence:
                    self._report((self._transitions.signal(evidence),))
                else:
                    self._transitions.control(evidence)
            if type(evidence) is IngressFault:
                self._fail("notification signal ingress fault")

        handle = connection.signal_subscribe(
            sender, iface, member, path, arg0, self._gio.DBusSignalFlags.NO_MATCH_RULE,
            signal, None)
        self._handles[kind] = handle
        if not self._ingress.register_local(ticket, connection, handle):
            raise RuntimeError("local subscription rejected")
        if not self._ingress.begin_match(ticket, connection, handle):
            raise RuntimeError("match reservation rejected")
        self._attempted.append(kind)

        def accept(value, error):
            if (error is not None or value != ()
                    or not self._ingress.confirm_match(ticket, connection, handle)):
                self._ingress.fail_subscription(ticket, connection)
                self._fail("match readiness unconfirmed")
            else:
                self._phase = "match-close" if kind is SignalKind.OWNER else "lookup"

        self._call("AddMatch", "(s)", (MATCH_RULES[kind],), "()", accept)

    def _initial_lookup(self):
        connection = self._connection
        ticket = self._ingress.begin_lookup(self._binding, connection)
        self._lookup = ticket

        def accept(value, error):
            self._lookup = None
            if error is None:
                try:
                    owner, = value
                    evidence = OwnerEvidence(OwnerStatus.KNOWN, owner)
                except (ValueError, TypeError):
                    evidence = OwnerEvidence(OwnerStatus.UNKNOWN)
            elif self._gio.DBusError.get_remote_error(error) == "org.freedesktop.DBus.Error.NameHasNoOwner":
                evidence = OwnerEvidence(OwnerStatus.ABSENT)
            else:
                evidence = OwnerEvidence(OwnerStatus.UNKNOWN)
            observed = self._ingress.complete_lookup(ticket, connection, evidence)
            if observed is None or evidence.status is OwnerStatus.UNKNOWN:
                self._fail("initial owner lookup unqualified")
                return
            self._transitions = NotificationStateTransitions(
                self._journal, self._ledger, self._ingress, self._binding, connection,
                GioAsyncDriver(self._gio, self._glib, connection=connection), clock=self._clock,
                authorize=self._authorize, on_terminal=self._on_terminal)
            self._phase = "ready"

        self._call("GetNameOwner", "(s)", (SERVICE,), "(s)", accept)

    def submit(self, request):
        self._check()
        return self.ready and self._transitions.submit(request)

    def persist_recognition(self, state, *, revision):
        self._check()
        # Before bootstrap, or with no qualified bus, recognition still owns
        # the journal. Once composed, route through the same transition owner
        # even when the connection is retiring, so episode state stays aligned.
        if self._transitions is None:
            return self._journal.persist_recognition(state, revision=revision)
        return self._transitions.persist_recognition(state, revision=revision)

    @property
    def external_uncertainty(self):
        self._check()
        return self._transitions is not None and self._transitions.external_uncertainty

    @property
    def recovery_restriction(self):
        self._check()
        return self._transitions.recovery_restriction if self.ready else ""

    def begin_cleanup(self):
        self._check()
        return self._transitions.begin_cleanup() if self.ready else None

    def queue_cleanup(self, identity):
        self._check()
        return self._transitions.queue_cleanup(identity) if self.ready else None

    def resolve_cleanup(self):
        self._check()
        return self._transitions.resolve_cleanup() if self.ready else None

    def retry_persistence(self):
        self._check()
        return self._journal.retry()

    def begin_shutdown(self, *, deadline=None):
        self._check()
        limit = self._clock() + SHUTDOWN_SECONDS
        if deadline is not None:
            if type(deadline) not in (int, float) or not isfinite(deadline) or deadline < 0:
                raise ValueError("invalid shutdown deadline")
            limit = min(limit, deadline)
        if self._phase == "stopped":
            return
        if self._phase in ("drain", "remove", "close", "settle"):
            self._deadline = min(self._deadline, limit)
            if self._transitions is not None:
                self._report(self._transitions.begin_shutdown(deadline=self._deadline))
            return
        self._phase = "drain"
        self._deadline = limit
        if self._lookup is not None:
            self._ingress.abandon_lookup(self._lookup, self._connection)
            self._lookup = None
        self._cancel_flight()
        if self._transitions is not None:
            self._report(self._transitions.begin_shutdown(deadline=self._deadline))

    def _retire_local(self):
        if self._retired:
            return
        self._retired = True
        if self._binding is not None:
            self._ingress.retire(self._binding, self._connection)
        if self._transitions is not None:
            self._transitions.lose_binding()
        for handle in self._handles.values():
            try:
                self._connection.signal_unsubscribe(handle)
            except Exception:
                self._note("local unsubscribe failed")
        self._handles.clear()
        if self._closed_handler is not None:
            try:
                self._connection.disconnect(self._closed_handler)
            except Exception:
                self._note("closed handler disconnect failed")
            self._closed_handler = None

    def _remove(self):
        kind = self._attempted.pop()
        def accept(value, error):
            if error is not None or value != ():
                self._note("match removal unconfirmed; private close required")
        self._call("RemoveMatch", "(s)", (MATCH_RULES[kind],), "()", accept, removal=True)

    def _finish_retirement(self):
        drained = self._transitions is None or (
            self._transitions.shutdown_complete and not self._transitions.shutdown_overrun)
        closed = self._connection is None or self._connection.is_closed()
        if not self.overrun and closed and (self._outstanding or not drained):
            # A private connection close revokes wire authority, not proof
            # that every cancelled callback has actually been dispatched.
            self._phase = "settle"
            return
        self.retirement_complete = (not self.overrun and not self._outstanding
                                    and not self._acquisition_pending and drained and closed)
        self._phase = "stopped"

    def _close(self):
        connection = self._connection
        def accept(value, error):
            if error is not None or value is not True or not connection.is_closed():
                self._note("private connection closure unconfirmed")
            self._finish_retirement()
        self._issue(lambda cancel, done, _ms: connection.close(cancel, done, None),
                    lambda source, result: source.close_finish(result), accept)

    def pump(self):
        """One owner turn. No synchronous D-Bus calls or blocking joins."""
        self._check()
        if self._phase in ("new", "stopped"):
            return
        if self._phase == "ready":
            self._report(self._transitions.pump())
            return
        closing = self._phase in ("drain", "remove", "close", "settle")
        if self._clock() >= self._deadline:
            if not closing:
                self._fail("startup deadline")
            else:
                self._cancel_flight()
                self.overrun = True
                self._note("adapter retirement deadline")
                self._retire_local()
                if self._connection is not None:
                    self._best_effort_close(self._connection)
                self._finish_retirement()
            return
        if self._flight is not None:
            if self._clock() >= self._flight[2]:
                if self._phase == "remove":
                    self._cancel_flight()
                    self._note("match removal deadline")
                else:
                    self._fail("lifecycle call deadline")
            return
        try:
            if self._phase == "connect":
                self._connect()
            elif self._phase == "match-owner":
                self._match(SignalKind.OWNER)
            elif self._phase == "match-close":
                self._match(SignalKind.CLOSE)
            elif self._phase == "lookup":
                self._initial_lookup()
            elif self._phase == "drain":
                if self._transitions is not None:
                    self._report(self._transitions.pump())
                    if not self._transitions.shutdown_complete:
                        return
                if self._acquisition_pending:
                    return
                self._retire_local()
                self._phase = "remove"
            elif self._phase == "remove":
                if self._connection is None or self._connection.is_closed():
                    self._finish_retirement()
                elif self._attempted:
                    self._remove()
                else:
                    self._phase = "close"
            elif self._phase == "close":
                if self._connection.is_closed():
                    self._finish_retirement()
                else:
                    self._close()
            elif self._phase == "settle":
                self._finish_retirement()
        except Exception as exc:
            if closing:
                self._note(f"retirement: {type(exc).__name__}")
                self.overrun = True
                if self._connection is not None:
                    self._best_effort_close(self._connection)
                self._finish_retirement()
            else:
                self._fail(f"lifecycle: {type(exc).__name__}")
