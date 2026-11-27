"""Deterministic Gio doubles; no session bus, desktop or audio access."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from test_notification_reconciliation import Clock, Connection, Variant
from test_notification_persistence import state_for
from space_weather_monitor.notification_async_transport import (
    NotificationRequest, Operation, TransactionId,
)
from space_weather_monitor.notification_live_adapter import NotificationLiveAdapter, MATCH_RULES
from space_weather_monitor.notification_persistence import DurableStateStore, ExposureJournal, Phase
from space_weather_monitor.notification_reconciliation import OutcomeKind
from space_weather_monitor.notification_signal_ingress import SignalKind
from space_weather_monitor.notification_transport import DBUS_SERVICE, DBUS_PATH, SERVICE, INTERFACE, PATH


class Cancel:
    cancelled = False

    def cancel(self):
        self.cancelled = True

    def is_cancelled(self):
        return self.cancelled


class FakeContext:
    owned = True

    def is_owner(self):
        return self.owned


class Bus(Connection):
    def __init__(self):
        self.calls = []
        self.subs = {}
        self.unsubscribed = []
        self.closed = False
        self.closes = []
        self.finished = 0
        self.exit_on_close = True
        self.handler = None

    def is_closed(self):
        return self.closed

    def set_exit_on_close(self, value):
        self.exit_on_close = value

    def connect(self, name, callback):
        assert name == "closed"
        self.handler = callback
        return 99

    def disconnect(self, handle):
        assert handle == 99
        self.handler = None

    def signal_subscribe(self, *args):
        handle = len(self.subs) + 1
        self.subs[handle] = args
        return handle

    def signal_unsubscribe(self, handle):
        self.unsubscribed.append(handle)

    def call(self, *args):
        self.calls.append(args)

    def call_finish(self, result):
        self.finished += 1
        if isinstance(result, Exception):
            raise result
        return result

    def reply(self, signature="()", value=(), *, index=-1, error=None):
        self.calls[index][-2](self, error if error is not None else Variant(signature, value), None)

    def close(self, cancel, done, data):
        self.closes.append((cancel, done, data))

    def close_finish(self, result):
        if isinstance(result, Exception):
            raise result
        return result

    def finish_close(self):
        self.closed = True
        self.closes[-1][1](self, True, None)

    def signal(self, handle, sender, path, iface, name, signature, value):
        self.subs[handle][-2](self, sender, path, iface, name, Variant(signature, value), None)


class Gio:
    Cancellable = Cancel
    DBusConnectionFlags = SimpleNamespace(AUTHENTICATION_CLIENT=1, MESSAGE_BUS_CONNECTION=2)
    DBusSignalFlags = SimpleNamespace(NO_MATCH_RULE=4)
    DBusCallFlags = SimpleNamespace(NO_AUTO_START=8)
    DBusError = SimpleNamespace(get_remote_error=lambda error: getattr(error, "remote", None))

    def __init__(self):
        self.acquisitions = []
        self.DBusConnection = SimpleNamespace(
            new_for_address=lambda *args: self.acquisitions.append(args),
            new_for_address_finish=self.finish,
        )

    @staticmethod
    def finish(result):
        if isinstance(result, Exception):
            raise result
        return result


class LiveAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = DurableStateStore(Path(tmp.name) / "state.json")
        self.assertTrue(self.store.commit(state_for(0, active=False)).committed)
        self.journal = ExposureJournal(self.store, "session")
        self.clock = Clock()
        self.context = FakeContext()
        self.gio = Gio()
        self.bus = Bus()
        self.glib = SimpleNamespace(
            MainContext=SimpleNamespace(get_thread_default=lambda: self.context,
                                        default=lambda: self.context),
            Variant=Variant, VariantType=SimpleNamespace(new=lambda s: s),
        )
        self.outcomes = []
        self.adapter = NotificationLiveAdapter(
            self.journal, "unix:path=/isolated/fake", gio=self.gio, glib=self.glib,
            clock=self.clock, on_outcome=self.outcomes.append)

    def connect(self):
        self.adapter.start()
        self.adapter.pump()
        args = self.gio.acquisitions[-1]
        self.assertEqual(args[:2], ("unix:path=/isolated/fake", 3))
        args[-2](None, self.bus, None)
        self.assertFalse(self.bus.exit_on_close)

    def match(self, kind):
        self.adapter.pump()
        call = self.bus.calls[-1]
        self.assertEqual(call[:4], (DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE, "AddMatch"))
        self.assertEqual(call[4].unpack(), (MATCH_RULES[kind],))
        self.assertEqual(call[6], self.gio.DBusCallFlags.NO_AUTO_START)
        self.bus.reply()

    def lookup(self):
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "GetNameOwner")

    def ready(self):
        self.connect()
        self.match(SignalKind.OWNER)
        self.match(SignalKind.CLOSE)
        self.lookup()
        self.bus.reply("(s)", (":1.42",))
        self.assertTrue(self.adapter.ready)

    def request(self, seq=1, **changes):
        args = dict(identity=TransactionId("session", seq), operation=Operation.PUBLISH,
                    origin="manual", kind="test", title="Test", admitted_at=self.clock(),
                    config_revision=0, snapshot_generation=0)
        args.update(changes)
        return NotificationRequest(**args)

    def recognize(self, **changes):
        state = self.journal.state
        state["channels"]["notification"].update(changes)
        return self.adapter.persist_recognition(state, revision=self.journal.revision)

    def publish(self, request, ident=42):
        self.assertTrue(self.adapter.submit(request))
        self.adapter.pump()  # bound CONNECT completes inline without reacquisition
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "Notify")
        self.assertEqual(self.bus.calls[-1][0], ":1.42")
        self.bus.reply("(u)", (ident,))
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "GetNameOwner")
        self.bus.reply("(s)", (":1.42",))
        self.adapter.pump()

    def adopt(self):
        self.assertTrue(self.recognize(episode=1, active=True).committed)
        self.publish(self.request(origin="production", kind="kp_notification",
                                  episode=1, kp_class=6))
        self.assertEqual(self.outcomes[-1].kind, OutcomeKind.ADOPTED)
        self.assertIsNotNone(self.adapter.slot)

    def finish_shutdown(self):
        self.adapter.pump()
        for kind in (SignalKind.CLOSE, SignalKind.OWNER):
            self.adapter.pump()
            call = self.bus.calls[-1]
            self.assertEqual(call[3], "RemoveMatch")
            self.assertEqual(call[4].unpack(), (MATCH_RULES[kind],))
            self.bus.reply()
        self.adapter.pump()
        self.adapter.pump()
        self.bus.finish_close()
        self.assertTrue(self.adapter.stopped)
        self.assertTrue(self.adapter.retirement_complete)

    def test_zero_episode_independent_notification_and_exact_connection(self):
        self.ready()
        self.publish(self.request())
        self.assertEqual(len(self.gio.acquisitions), 1)
        self.assertIsNone(self.adapter.slot)
        self.assertIsNone(self.journal.exposure)
        self.assertEqual(self.journal.state["channels"]["notification"]["episode"], 0)

    def test_no_readiness_before_both_matches_and_baseline(self):
        self.connect()
        self.adapter.pump()
        self.assertFalse(self.adapter.submit(self.request()))
        self.assertFalse(self.adapter.ready)
        self.assertEqual(len(self.bus.calls), 1)
        self.assertEqual(self.bus.subs[1][5], 4)
        self.bus.reply()
        self.match(SignalKind.CLOSE)
        self.assertFalse(self.adapter.ready)
        self.lookup()
        self.assertFalse(self.adapter.ready)
        self.bus.reply("(s)", (":1.42",))
        self.assertTrue(self.adapter.ready)

    def test_signal_invalidates_original_lookup(self):
        self.connect()
        self.match(SignalKind.OWNER)
        self.match(SignalKind.CLOSE)
        self.lookup()
        self.bus.signal(1, DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE,
                        "NameOwnerChanged", "(sss)", (SERVICE, ":1.42", ":1.43"))
        self.bus.reply("(s)", (":1.42",))
        self.assertFalse(self.adapter.ready)
        self.assertIn("lookup unqualified", self.adapter.diagnostic)

    def test_shutdown_removes_both_rules_before_private_close(self):
        self.ready()
        self.adapter.begin_shutdown()
        self.assertFalse(self.adapter.submit(self.request()))
        self.finish_shutdown()
        self.assertEqual(self.bus.unsubscribed, [1, 2])
        self.assertIsNone(self.bus.handler)

    def test_shared_shutdown_deadline_caps_lifecycle_call_timeout(self):
        self.ready()
        deadline = self.clock() + 2
        self.adapter.begin_shutdown(deadline=deadline)
        self.adapter.pump()
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "RemoveMatch")
        self.assertLessEqual(self.bus.calls[-1][7], 2000)
        self.clock.now += 1
        self.adapter.begin_shutdown(deadline=self.clock() + 5)
        self.clock.now += 1
        self.adapter.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertTrue(self.adapter.overrun)
        self.assertFalse(self.adapter.retirement_complete)

    def test_failed_addmatch_retains_attempt_for_removal(self):
        self.connect()
        self.adapter.pump()
        self.bus.reply(error=RuntimeError("ambiguous"))
        self.adapter.pump()
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "RemoveMatch")
        self.assertEqual(self.bus.calls[-1][4].unpack(), (MATCH_RULES[SignalKind.OWNER],))
        self.bus.reply()
        self.adapter.pump()
        self.adapter.pump()
        self.bus.finish_close()
        self.assertTrue(self.adapter.retirement_complete)
        self.assertFalse(self.adapter.ready)

    def test_shutdown_with_owned_popup_preserves_unresolved_exposure(self):
        self.ready()
        self.adopt()
        self.adapter.begin_shutdown()
        self.finish_shutdown()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertEqual(self.store.load().state["kp_notification_exposure"]["phase"],
                         "unresolved_exposure")

    def test_inactive_same_episode_close_does_not_acknowledge(self):
        self.ready()
        self.adopt()
        self.assertTrue(self.recognize(active=False).committed)
        self.bus.signal(2, ":1.42", PATH, INTERFACE, "NotificationClosed", "(uu)", (42, 2))
        self.assertIsNone(self.adapter.slot)
        self.assertIsNone(self.journal.exposure)
        self.assertFalse(self.journal.state["channels"]["notification"]["acknowledged"])

    def test_acquisition_timeout_never_authorizes_late_connection(self):
        self.adapter.start()
        self.adapter.pump()
        args = self.gio.acquisitions[-1]
        self.clock.now += 5
        self.adapter.pump()
        self.assertTrue(args[-3].cancelled)
        self.clock.now += 5
        self.adapter.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertFalse(self.adapter.retirement_complete)
        args[-2](None, self.bus, None)
        self.assertFalse(self.adapter.ready)
        self.assertEqual(len(self.bus.closes), 1)
        self.assertFalse(self.bus.subs)

    def test_closed_connection_does_not_prove_cancelled_callback_drain(self):
        self.connect()
        self.adapter.pump()
        pending = self.bus.calls[-1]
        self.adapter.begin_shutdown()
        self.adapter.pump()
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "RemoveMatch")
        self.bus.reply()
        self.adapter.pump()
        self.adapter.pump()
        self.bus.finish_close()
        self.assertFalse(self.adapter.stopped)
        self.assertFalse(self.adapter.retirement_complete)
        pending[-2](self.bus, Variant("()", ()), None)
        self.adapter.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertTrue(self.adapter.retirement_complete)

    def test_missing_callback_drain_has_bounded_incomplete_retirement(self):
        self.connect()
        self.adapter.pump()
        self.adapter.begin_shutdown()
        self.adapter.pump()
        self.adapter.pump()
        self.bus.reply()
        self.adapter.pump()
        self.adapter.pump()
        self.bus.finish_close()
        self.clock.now += 5
        self.adapter.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertTrue(self.adapter.overrun)
        self.assertFalse(self.adapter.retirement_complete)

    def test_shutdown_after_mutation_handoff_keeps_uncertainty(self):
        self.ready()
        self.assertTrue(self.recognize(episode=1, active=True).committed)
        request = self.request(origin="production", kind="kp_notification",
                               episode=1, kp_class=6)
        self.assertTrue(self.adapter.submit(request))
        self.adapter.pump()
        self.adapter.pump()
        self.bus.reply("(s)", (":1.42",))
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "Notify")
        self.adapter.begin_shutdown()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.bus.reply("(u)", (42,))
        self.finish_shutdown()
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)
        self.assertIsNone(self.adapter.slot)

    def test_initial_absence_is_not_delivery_authority(self):
        self.connect()
        self.match(SignalKind.OWNER)
        self.match(SignalKind.CLOSE)
        self.lookup()
        error = RuntimeError("absent")
        error.remote = "org.freedesktop.DBus.Error.NameHasNoOwner"
        self.bus.reply(error=error)
        self.assertTrue(self.adapter.ready)
        self.assertTrue(self.adapter.submit(self.request()))
        self.adapter.pump()
        self.adapter.pump()
        self.bus.reply(error=error)
        self.adapter.pump()
        self.assertFalse(any(call[3] == "Notify" for call in self.bus.calls))
        self.assertIsNone(self.journal.exposure)

    def test_context_guard_rejects_nonowner(self):
        self.context.owned = False
        with self.assertRaises(RuntimeError):
            self.adapter.start()

    def test_connection_closed_fences_live_slot(self):
        self.ready()
        self.adopt()
        self.bus.closed = True
        self.bus.handler(self.bus, True, None)
        self.adapter.pump()
        self.adapter.pump()
        self.assertTrue(self.adapter.stopped)
        self.assertEqual(self.journal.exposure.phase, Phase.UNRESOLVED)

    def test_shutdown_during_pending_match_ignores_late_success(self):
        self.connect()
        self.adapter.pump()
        self.adapter.begin_shutdown()
        self.assertTrue(self.bus.calls[-1][-3].cancelled)
        self.bus.reply()
        self.assertFalse(self.adapter.ready)
        self.adapter.pump()
        self.adapter.pump()
        self.assertEqual(self.bus.calls[-1][3], "RemoveMatch")


if __name__ == "__main__":
    unittest.main()
