"""Offline KPA-04B qualification. No real bus, GLib loop or notifications."""
from dataclasses import FrozenInstanceError, replace
from threading import Thread
from types import SimpleNamespace
import unittest

from space_weather_monitor.notification_async_transport import (
    Advance, Admission, AsyncNotificationTransport, BoundMutation, Exposure, GioAsyncDriver, NotificationRequest,
    Operation, ReplyKind, Stage, Status, TransactionId, TransactionResult,
    WireReply, WireStamp, WAIT_CAPACITY, WAIT_SECONDS, TRANSACTION_SECONDS, SHUTDOWN_SECONDS,
)
from space_weather_monitor.notification_ownership import BusBinding
from space_weather_monitor.notification_transport import SERVICE


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeDriver:
    def __init__(self):
        self.calls = []
        self.cancelled = []
        self.raise_stage = None
        self.inline_cancel = False

    def start(self, stage, request, owner, timeout_ms, done):
        index = len(self.calls)
        self.calls.append((stage, request, owner, timeout_ms, done))
        if stage is self.raise_stage:
            raise RuntimeError("submission state unknown")

        def cancel():
            self.cancelled.append(index)
            if self.inline_cancel:
                done(WireReply(ReplyKind.ERROR, diagnostic="cancel callback"))

        return cancel

    def reply(self, value=None, kind=ReplyKind.OK, diagnostic="", index=-1):
        self.calls[index][-1](WireReply(kind, value, diagnostic))


def allow(_request, _owner):
    return None


def request(seq, clock, **kwargs):
    values = dict(identity=TransactionId("session", seq), operation=Operation.PUBLISH,
                  origin="production", kind="kp_notification", admitted_at=clock(),
                  config_revision=1, snapshot_generation=1, title="Kp alert",
                  body="Kp 6", urgency="critical", episode=1, kp_class=6)
    values.update(kwargs)
    return NotificationRequest(**values)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.driver = FakeDriver()
        self.transport = AsyncNotificationTransport("session", self.driver, clock=self.clock)

    def pump(self, authorize=allow):
        return self.transport.advance(authorize)

    def start(self, req=None):
        self.assertTrue(self.transport.submit(req or request(1, self.clock)).accepted)
        self.assertEqual((), self.pump().results)
        self.assertEqual(Stage.CONNECT, self.driver.calls[-1][0])

    def before(self):
        self.driver.reply()
        self.assertEqual((), self.pump().results)
        self.assertEqual(Stage.OWNER_BEFORE, self.driver.calls[-1][0])

    def mutate(self, owner=":1.42", authorize=allow):
        self.driver.reply(owner)
        self.assertEqual((), self.pump(authorize).results)
        self.assertEqual(Stage.MUTATE, self.driver.calls[-1][0])

    def after(self, value=92):
        self.driver.reply(value)
        self.assertEqual((), self.pump().results)
        self.assertEqual(Stage.OWNER_AFTER, self.driver.calls[-1][0])

    def test_immutable_envelopes(self):
        req = request(1, self.clock)
        with self.assertRaises(FrozenInstanceError):
            req.title = "other"
        with self.assertRaises(ValueError):
            replace(req, body={"mutable": True})
        with self.assertRaises(ValueError):
            replace(req, notification_id=1)
        with self.assertRaises(ValueError):
            WireReply(ReplyKind.OK, ["mutable"])
        with self.assertRaises(ValueError):
            replace(req, origin="manual", notification_id=1, expected_owner=":1.42",
                    owner_epoch=1, slot_generation=1)
        with self.assertRaises(ValueError):
            TransactionResult(req.identity, Operation.PUBLISH, Status.COMPLETED,
                              Exposure.NOT_SENT, 100, 100, 100)
        with self.assertRaises(ValueError):
            Advance([])
        with self.assertRaises(ValueError):
            Admission(False)

    def test_connect_is_deferred_and_single_transaction(self):
        self.start()
        self.assertTrue(self.transport.submit(request(2, self.clock)).accepted)
        for _ in range(5):
            self.assertEqual((), self.pump().results)
        self.assertEqual(1, len(self.driver.calls))
        self.assertEqual(1, self.transport.waiting_count)
        self.assertEqual(1, self.transport.active_id.sequence)

    def test_success_is_wire_evidence_and_fifo(self):
        self.start()
        self.transport.submit(request(2, self.clock))
        self.before()
        self.mutate()
        self.after()
        self.driver.reply(":1.42")
        result, = self.pump().results
        self.assertEqual(Status.COMPLETED, result.status)
        self.assertEqual(Exposure.REPLY_RECEIVED, result.exposure)
        self.assertEqual((0, 92), (result.requested_id, result.returned_id))
        self.assertEqual((":1.42", ":1.42"), (result.owner_before, result.owner_after))
        self.assertEqual(4, len(self.driver.calls))
        self.assertIsNone(self.transport.active_id)
        self.pump()
        self.assertEqual(2, self.transport.active_id.sequence)

    def test_bounded_waiting_capacity_and_no_manual_bypass(self):
        self.start()
        for seq in range(2, WAIT_CAPACITY + 2):
            self.assertTrue(self.transport.submit(request(seq, self.clock)).accepted)
        a = self.transport.submit(request(WAIT_CAPACITY + 2, self.clock, origin="manual"))
        self.assertFalse(a.accepted)
        self.assertEqual(Status.SATURATED, a.result.status)
        self.assertEqual(WAIT_CAPACITY, self.transport.waiting_count)
        self.assertEqual(WAIT_CAPACITY, self.transport.high_water)

    def test_initial_suppression_and_duplicate_identity(self):
        a = self.transport.submit(request(1, self.clock, suppression="muted"))
        self.assertEqual(Status.SUPPRESSED, a.result.status)
        with self.assertRaises(ValueError):
            self.transport.submit(request(1, self.clock))
        self.assertEqual((), self.pump().results)
        self.assertEqual([], self.driver.calls)

    def test_foreign_and_nonmonotonic_identity(self):
        with self.assertRaises(ValueError):
            self.transport.submit(request(1, self.clock, identity=TransactionId("foreign", 1)))
        self.transport.submit(request(5, self.clock))
        with self.assertRaises(ValueError):
            self.transport.submit(request(4, self.clock))
        with self.assertRaises(ValueError):
            self.transport.submit(request(5, self.clock))

    def test_owner_thread_required_for_operations_and_callbacks(self):
        self.start()
        rejected = []
        def other():
            for action in (
                lambda: self.transport.submit(request(2, self.clock)),
                self.pump, self.transport.cancel_active, self.transport.begin_shutdown,
                lambda: self.driver.reply(),
            ):
                try:
                    action()
                except RuntimeError:
                    rejected.append(True)
        t = Thread(target=other)
        t.start()
        t.join(1)
        self.assertEqual([True] * 5, rejected)
        self.before()

    def test_queue_expiration_while_fenced(self):
        self.start()
        self.transport.submit(request(2, self.clock))
        self.clock.advance(5)
        result, = self.pump().results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertTrue(self.transport.draining)
        self.clock.advance(WAIT_SECONDS - 5)
        result, = self.pump().results
        self.assertEqual(Status.EXPIRED, result.status)
        self.assertEqual(1, len(self.driver.calls))
        self.assertEqual(0, self.transport.waiting_count)

    def test_expired_on_submit(self):
        req = request(1, self.clock)
        self.clock.advance(WAIT_SECONDS)
        a = self.transport.submit(req)
        self.assertEqual(Status.EXPIRED, a.result.status)

    def test_method_timeout_cancels_and_fences_until_callback(self):
        self.start()
        self.before()
        self.transport.submit(request(2, self.clock))
        self.assertEqual(5000, self.driver.calls[-1][3])
        self.clock.advance(5)
        result, = self.pump().results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual([1], self.driver.cancelled)
        self.assertTrue(self.transport.draining)
        self.pump()
        self.assertEqual(2, len(self.driver.calls))
        self.driver.reply(":1.42")
        batch = self.pump()
        self.assertEqual((), batch.results)
        self.assertEqual(Stage.OWNER_BEFORE, batch.retired.stage)
        self.assertFalse(self.transport.draining)
        self.pump()
        self.assertEqual(Stage.CONNECT, self.driver.calls[-1][0])
        self.assertEqual(2, self.transport.active_id.sequence)

    def test_shared_transaction_budget_shrinks_method_timeout(self):
        self.start()
        # Wire replies are timely, but owner-pump scheduling consumes budget.
        self.clock.advance(4)
        self.driver.reply()
        self.clock.advance(2)
        self.pump()
        self.clock.advance(4)
        self.driver.reply(":1.42")
        self.clock.advance(2)
        self.pump()
        self.clock.advance(4)
        self.driver.reply(92)
        self.clock.advance(2)
        self.pump()
        self.assertEqual(Stage.OWNER_AFTER, self.driver.calls[-1][0])
        self.assertEqual(2000, self.driver.calls[-1][3])
        self.clock.advance(2)
        result, = self.pump().results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertEqual(Exposure.REPLY_RECEIVED, result.exposure)
        self.assertEqual(TRANSACTION_SECONDS, result.finished_at - result.started_at)

    def test_final_reply_arrived_on_time_but_admission_deadline_passed(self):
        self.start()
        self.clock.advance(4)
        self.driver.reply()
        self.clock.advance(2)
        self.pump()
        self.clock.advance(4)
        self.driver.reply(":1.42")
        self.clock.advance(2)
        self.pump()
        self.clock.advance(4)
        self.driver.reply(92)
        self.clock.advance(2)
        self.pump()
        self.clock.advance(1)
        self.driver.reply(":1.42")
        self.clock.advance(1)
        result, = self.pump().results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertEqual(ReplyKind.OK, result.reply_kind)
        self.assertEqual(Stage.OWNER_AFTER, result.terminal_stage)
        self.assertEqual(92, result.returned_id)

    def test_malformed_unique_owner_rejected_before_mutation(self):
        self.start()
        self.before()
        self.driver.reply(":not unique")
        result, = self.pump().results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertEqual(2, len(self.driver.calls))

    def test_no_send_if_transaction_deadline_passes_during_authorization(self):
        self.start()
        self.before()
        self.driver.reply(":1.42")
        def authorize(_r, _owner):
            self.clock.advance(TRANSACTION_SECONDS)
        result, = self.pump(authorize).results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertEqual(2, len(self.driver.calls))

    def test_authorization_rechecked_before_mutation(self):
        self.start()
        self.before()
        self.driver.reply(":1.42")
        result, = self.pump(lambda *_: "muted").results
        self.assertEqual(Status.SUPPRESSED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertEqual(Stage.MUTATE, result.terminal_stage)
        self.assertIsNone(result.reply_kind)
        self.assertEqual(2, len(self.driver.calls))

    def test_authorization_exception_does_not_send(self):
        self.start()
        self.before()
        self.driver.reply(":1.42")
        def fail(*_):
            raise ValueError("bad policy")
        result, = self.pump(fail).results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)

    def test_pre_send_owner_mismatch_does_not_retry(self):
        req = request(1, self.clock, notification_id=92, expected_owner=":1.42",
                      owner_epoch=1, slot_generation=1)
        self.start(req)
        self.before()
        self.driver.reply(":1.50")
        result, = self.pump().results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertEqual(2, len(self.driver.calls))

    def test_pre_send_error_vs_post_send_uncertainty(self):
        self.start()
        self.before()
        self.driver.reply(kind=ReplyKind.NO_OWNER, diagnostic="confirmed absence")
        result, = self.pump().results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertEqual("confirmed absence", result.diagnostic)
        self.assertEqual(ReplyKind.NO_OWNER, result.reply_kind)
        self.assertEqual(Stage.OWNER_BEFORE, result.terminal_stage)
        self.start(request(2, self.clock))
        self.before()
        self.mutate()
        self.driver.reply(kind=ReplyKind.ERROR, diagnostic="no reply")
        result, = self.pump().results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertEqual(Exposure.POSSIBLY_SENT, result.exposure)
        self.assertEqual(ReplyKind.ERROR, result.reply_kind)
        self.assertEqual(Stage.MUTATE, result.terminal_stage)

    def test_post_send_owner_mismatch_keeps_wire_id(self):
        self.start()
        self.before()
        self.mutate()
        self.after()
        self.driver.reply(":1.50")
        result, = self.pump().results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertEqual(92, result.returned_id)
        self.assertEqual((":1.42", ":1.50"), (result.owner_before, result.owner_after))

    def test_replacement_mismatch_keeps_id_for_future_cleanup(self):
        req = request(1, self.clock, notification_id=92, expected_owner=":1.42",
                      owner_epoch=1, slot_generation=1)
        self.start(req)
        self.before()
        self.mutate()
        self.driver.reply(115)
        result, = self.pump().results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertEqual((92, 115), (result.requested_id, result.returned_id))
        self.assertEqual(3, len(self.driver.calls))  # no unqualified cleanup

    def test_close_refuses_owner_mismatch_without_mutation(self):
        req = request(1, self.clock, operation=Operation.CLOSE, origin="control",
                      notification_id=92, expected_owner=":1.42", owner_epoch=1,
                      slot_generation=1)
        self.start(req)
        self.before()
        self.driver.reply(":1.50")
        result, = self.pump().results
        self.assertEqual(Status.FAILED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertEqual(":1.50", result.owner_before)
        self.assertEqual(2, len(self.driver.calls))

    def test_inline_driver_replies_never_reenter_or_chain_calls(self):
        calls = []
        def start(stage, req, owner, timeout_ms, done):
            calls.append(stage)
            value = {Stage.CONNECT: None, Stage.OWNER_BEFORE: ":1.42",
                     Stage.MUTATE: 92, Stage.OWNER_AFTER: ":1.42"}[stage]
            done(WireReply(ReplyKind.OK, value))
            return lambda: None
        self.transport = AsyncNotificationTransport(
            "session", SimpleNamespace(start=start), clock=self.clock)
        self.transport.submit(request(1, self.clock))
        for count in range(1, 5):
            self.assertEqual((), self.pump().results)
            self.assertEqual(count, len(calls))
        result, = self.pump().results
        self.assertEqual(Status.COMPLETED, result.status)
        self.assertEqual(4, len(calls))

    def test_close_requires_bound_id_and_reports_wire_reply_not_popup_retirement(self):
        with self.assertRaises(ValueError):
            request(1, self.clock, operation=Operation.CLOSE, origin="control")
        req = request(1, self.clock, operation=Operation.CLOSE, origin="control",
                      notification_id=92, expected_owner=":1.42", owner_epoch=1,
                      slot_generation=1)
        self.start(req)
        self.before()
        self.mutate()
        self.after(None)
        self.driver.reply(":1.42")
        result, = self.pump().results
        self.assertEqual(Status.COMPLETED, result.status)
        self.assertEqual(Operation.CLOSE, result.operation)
        self.assertIsNone(result.returned_id)

    def test_duplicate_old_callback_cannot_advance_current_stage(self):
        self.start()
        self.driver.reply()
        self.driver.reply(index=0)
        self.pump()
        self.driver.reply(index=0)
        self.assertEqual((), self.pump().results)
        self.assertEqual(2, len(self.driver.calls))
        self.mutate()

    def test_cancel_before_send_and_inline_cancel_callback(self):
        self.start()
        self.driver.inline_cancel = True
        result = self.transport.cancel_active()
        self.assertEqual(Status.CANCELLED, result.status)
        self.assertEqual(Exposure.NOT_SENT, result.exposure)
        self.assertTrue(self.transport.draining)
        batch = self.pump()
        self.assertEqual((), batch.results)
        self.assertEqual(Stage.CONNECT, batch.retired.stage)
        self.assertFalse(self.transport.draining)
        self.assertIsNone(self.transport.cancel_active())

    def test_cancel_after_send_is_uncertain_and_late_reply_is_not_success(self):
        self.start()
        self.before()
        self.mutate()
        result = self.transport.cancel_active()
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.driver.reply(92)
        batch = self.pump()
        self.assertEqual((), batch.results)
        self.assertEqual(92, batch.retired.reply.value)
        self.driver.reply(93)
        self.assertIsNone(self.pump().retired)

    def test_driver_start_exception_fails_closed_without_second_call(self):
        self.driver.raise_stage = Stage.MUTATE
        self.start()
        self.before()
        self.driver.reply(":1.42")
        result, = self.pump().results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertTrue(self.transport.draining)
        self.transport.submit(request(2, self.clock))
        self.pump()
        self.assertEqual(3, len(self.driver.calls))

    def test_late_reply_cannot_claim_success(self):
        self.start()
        self.before()
        self.mutate()
        self.clock.advance(5)
        self.driver.reply(92)
        batch = self.pump()
        result, = batch.results
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertEqual(92, batch.retired.reply.value)

    def test_shutdown_retires_queue_and_fences_active(self):
        self.start()
        self.transport.submit(request(2, self.clock))
        results = self.transport.begin_shutdown()
        self.assertEqual([Status.CANCELLED, Status.CANCELLED], [r.status for r in results])
        self.assertEqual((), self.transport.begin_shutdown())
        self.assertFalse(self.transport.shutdown_complete)
        self.assertEqual(Status.CANCELLED,
                         self.transport.submit(request(3, self.clock)).result.status)
        self.driver.reply()
        self.assertIsNotNone(self.pump().retired)
        self.assertTrue(self.transport.shutdown_complete)
        self.assertFalse(self.transport.shutdown_overrun)

    def test_shutdown_absolute_deadline_cannot_be_extended(self):
        self.start()
        self.transport.begin_shutdown(deadline=self.clock() + 2)
        self.clock.advance(1)
        self.transport.begin_shutdown(deadline=self.clock() + 5)
        self.clock.advance(1)
        self.pump()
        self.assertTrue(self.transport.shutdown_overrun)
        self.assertFalse(self.transport.shutdown_complete)
        self.driver.reply()
        self.pump()
        self.assertTrue(self.transport.shutdown_complete)
        self.assertTrue(self.transport.shutdown_overrun)

    def test_shutdown_overrun_is_reported_even_if_callback_eventually_arrives(self):
        self.start()
        self.transport.begin_shutdown()
        self.clock.advance(SHUTDOWN_SECONDS)
        self.pump()
        self.assertTrue(self.transport.shutdown_overrun)
        self.assertFalse(self.transport.shutdown_complete)
        self.driver.reply()
        self.pump()
        self.assertTrue(self.transport.shutdown_complete)
        self.assertTrue(self.transport.shutdown_overrun)

    def test_pending_retirement_is_control_not_ordinary_capacity(self):
        self.start()
        for seq in range(2, WAIT_CAPACITY + 2):
            self.transport.submit(request(seq, self.clock))
        results = self.transport.retire_pending(lambda r: r.episode == 1, "rearm")
        self.assertEqual(WAIT_CAPACITY, len(results))
        self.assertEqual(0, self.transport.waiting_count)
        self.assertIsNotNone(self.transport.active_id)
        self.assertTrue(self.transport.submit(request(WAIT_CAPACITY + 2, self.clock)).accepted)


class CleanupControlTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.driver = FakeDriver()
        self.transport = AsyncNotificationTransport("session", self.driver, clock=self.clock)

    def cleanup(self, seq, deadline=None):
        return request(seq, self.clock, operation=Operation.CLOSE, origin="control",
                       kind="kp_cleanup", notification_id=92, expected_owner=":1.42",
                       owner_epoch=1, slot_generation=1,
                       cleanup_deadline=self.clock() + 20 if deadline is None else deadline,
                       cleanup_origin=TransactionId("session", 1))

    def test_reserved_control_slot_and_priority_under_full_ordinary_queue(self):
        for seq in range(1, WAIT_CAPACITY + 1):
            self.assertTrue(self.transport.submit(request(seq, self.clock)).accepted)
        control = self.cleanup(WAIT_CAPACITY + 1)
        self.assertTrue(self.transport.submit(control).accepted)
        self.assertEqual(WAIT_CAPACITY, self.transport.waiting_count)
        self.assertTrue(self.transport.control_waiting)
        self.assertEqual(Status.SATURATED, self.transport.submit(
            self.cleanup(WAIT_CAPACITY + 2)).result.status)
        self.transport.advance(allow)
        self.assertEqual(control, self.driver.calls[-1][1])
        self.assertFalse(self.transport.control_waiting)

    def test_control_deadline_includes_queue_wait(self):
        cleanup = self.cleanup(2, self.clock() + 2)
        self.transport.submit(cleanup)
        self.clock.advance(2)
        batch = self.transport.advance(allow)
        self.assertEqual(Status.EXPIRED, batch.results[0].status)
        self.assertEqual([], self.driver.calls)

    def test_reserved_control_retired_on_shutdown(self):
        cleanup = self.cleanup(2)
        self.transport.submit(cleanup)
        results = self.transport.begin_shutdown()
        self.assertEqual(cleanup.identity, results[0].identity)
        self.assertFalse(self.transport.control_waiting)

    def test_control_deadline_caps_call_budget(self):
        cleanup = self.cleanup(2, self.clock() + 2)
        self.transport.submit(cleanup)
        self.transport.advance(allow)
        self.assertEqual(2000, self.driver.calls[-1][3])
        self.clock.advance(2)
        self.assertEqual(Status.FAILED, self.transport.advance(allow).results[0].status)
        self.assertTrue(self.transport.draining)

    def test_cleanup_cannot_be_publish_or_reuse_origin(self):
        cleanup = self.cleanup(2)
        for changes in (dict(operation=Operation.PUBLISH), dict(cleanup_origin=cleanup.identity),
                        dict(cleanup_deadline=None), dict(cleanup_origin=None)):
            with self.assertRaises(ValueError):
                replace(cleanup, **changes)


class Variant:
    def __init__(self, signature, value):
        self.signature, self.value = signature, value

    def unpack(self):
        return self.value


class Cancel:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def is_cancelled(self):
        return self.cancelled


class FakeConnection:
    def __init__(self):
        self.calls = []
        self.finished = 0

    def call(self, *args):
        self.calls.append(args)

    def call_finish(self, res):
        self.finished += 1
        if isinstance(res, Exception):
            raise res
        return res


class FakeGio:
    BusType = SimpleNamespace(SESSION="session")
    DBusCallFlags = SimpleNamespace(NO_AUTO_START=1)
    Cancellable = Cancel
    DBusError = SimpleNamespace(get_remote_error=lambda exc: getattr(exc, "remote", None))

    def __init__(self):
        self.gets = []
        self.finished = 0
        self.connection = FakeConnection()

    def bus_get(self, *args):
        self.gets.append(args)

    def bus_get_finish(self, res):
        self.finished += 1
        if isinstance(res, Exception):
            raise res
        return res


class GioAdapterTests(unittest.TestCase):
    def setUp(self):
        self.gio = FakeGio()
        glib = SimpleNamespace(Variant=Variant, VariantType=SimpleNamespace(new=lambda s: s))
        self.adapter = GioAsyncDriver(self.gio, glib)
        self.clock = Clock()
        self.req = request(1, self.clock, suppress_sound=True)
        self.replies = []

    def connect(self):
        self.adapter.start(Stage.CONNECT, self.req, None, 5000, self.replies.append)
        self.assertEqual([], self.replies)
        self.gio.gets[-1][2](None, self.gio.connection, None)
        self.assertEqual(WireReply(ReplyKind.OK), self.replies[-1])

    def test_async_bus_acquisition_and_cancel(self):
        cancel = self.adapter.start(Stage.CONNECT, self.req, None, 5000, self.replies.append)
        self.assertEqual([], self.replies)
        cancel()
        self.assertTrue(self.gio.gets[-1][1].cancelled)
        self.gio.gets[-1][2](None, self.gio.connection, None)
        self.assertEqual(ReplyKind.ERROR, self.replies[-1].kind)
        self.assertEqual(1, self.gio.finished)
        self.assertIsNone(self.adapter._connection)

    def test_wire_signatures_unique_owner_and_no_auto_start(self):
        self.connect()
        self.adapter.start(Stage.OWNER_BEFORE, self.req, None, 4000, self.replies.append)
        call = self.gio.connection.calls[-1]
        self.assertEqual("GetNameOwner", call[3])
        self.assertEqual((SERVICE,), call[4].unpack())
        self.assertEqual((1, 4000), call[6:8])
        call[9](self.gio.connection, Variant("(s)", (":1.42",)), None)
        self.assertEqual(":1.42", self.replies[-1].value)
        self.adapter.start(Stage.MUTATE, self.req, ":1.42", 5000, self.replies.append)
        call = self.gio.connection.calls[-1]
        self.assertEqual((":1.42", "Notify"), (call[0], call[3]))
        self.assertEqual("(susssasa{sv}i)", call[4].signature)
        self.assertEqual(2, call[4].unpack()[6]["urgency"].unpack())
        self.assertTrue(call[4].unpack()[6]["suppress-sound"].unpack())
        call[9](self.gio.connection, Variant("(u)", (92,)), None)
        call[9](self.gio.connection, Variant("(u)", (93,)), None)
        self.assertEqual(92, self.replies[-1].value)
        self.assertEqual(2, self.gio.connection.finished)

    def test_typed_no_owner_distinct_from_generic_error(self):
        self.connect()
        for remote, expected in (
            ("org.freedesktop.DBus.Error.NameHasNoOwner", ReplyKind.NO_OWNER),
            ("org.freedesktop.DBus.Error.NoReply", ReplyKind.ERROR),
            (None, ReplyKind.ERROR),
        ):
            self.adapter.start(Stage.OWNER_BEFORE, self.req, None, 5000, self.replies.append)
            exc = RuntimeError("failure")
            exc.remote = remote
            call = self.gio.connection.calls[-1]
            call[9](self.gio.connection, exc, None)
            self.assertEqual(expected, self.replies[-1].kind)

    def test_callback_from_different_connection_is_rejected(self):
        self.connect()
        self.assertIs(self.gio.connection, self.adapter.connection)
        self.adapter.start(Stage.OWNER_BEFORE, self.req, None, 5000, self.replies.append)
        call = self.gio.connection.calls[-1]
        other = FakeConnection()
        call[9](other, Variant("(s)", (":1.42",)), None)
        self.assertEqual(ReplyKind.ERROR, self.replies[-1].kind)

    def test_bound_mutation_requires_same_binding_and_increasing_order(self):
        binding = BusBinding("session", 1, "a" * 32, ":1.100")
        submit = WireStamp(binding, 10)
        reply = WireReply(ReplyKind.OK, 92)
        evidence = BoundMutation(self.req.identity, ":1.42", submit)
        with self.assertRaises(ValueError):
            replace(evidence, received=WireStamp(binding, 10), reply=reply)
        with self.assertRaises(ValueError):
            replace(evidence, received=WireStamp(replace(binding, generation=2), 11), reply=reply)
        with self.assertRaises(ValueError):
            replace(evidence, received=WireStamp(binding, 11))
        with self.assertRaises(ValueError):
            replace(evidence, identity=TransactionId("other", 1))
        complete = replace(evidence, received=WireStamp(binding, 11), reply=reply)
        self.assertEqual(92, complete.reply.value)
        with self.assertRaises(FrozenInstanceError):
            complete.reply = None

    def test_close_uses_unique_owner_and_correct_signature(self):
        self.connect()
        req = replace(self.req, operation=Operation.CLOSE, origin="control",
                      notification_id=92, expected_owner=":1.42", owner_epoch=1,
                      slot_generation=1)
        self.adapter.start(Stage.MUTATE, req, ":1.42", 5000, self.replies.append)
        call = self.gio.connection.calls[-1]
        self.assertEqual((":1.42", "CloseNotification"), (call[0], call[3]))
        self.assertEqual(("(u)", (92,)), (call[4].signature, call[4].unpack()))
        call[9](self.gio.connection, Variant("()", ()), None)
        self.assertEqual(WireReply(ReplyKind.OK), self.replies[-1])


if __name__ == "__main__":
    unittest.main()
