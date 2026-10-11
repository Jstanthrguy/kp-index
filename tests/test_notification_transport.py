"""Offline notification transport regression; no session bus or popups."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from space_weather_monitor.notification_transport import (
    APP_NAME,
    INTERFACE,
    PATH,
    SERVICE,
    NotificationTransport,
    NotificationTransportError,
)


class FakeVariant:
    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def unpack(self):
        return self.value


class FakeVariantType:
    @staticmethod
    def new(signature):
        return signature


class FakeGLib:
    Variant = FakeVariant
    VariantType = FakeVariantType


class FakeConnection:
    def __init__(self):
        self.next_ids = [92]
        self.calls = []
        self.subscriptions = []
        self.unsubscriptions = []
        self.callback = None
        self.fail_method = None

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)
        self.callback = args[6]
        return 17

    def signal_unsubscribe(self, token):
        self.unsubscriptions.append(token)

    def call_sync(self, dest, path, iface, method, arguments, reply_type, flags, timeout, cancellable):
        self.calls.append((dest, path, iface, method, arguments, reply_type, flags, timeout, cancellable))
        if method == self.fail_method:
            raise RuntimeError("injected D-Bus failure")
        if method == "Notify":
            if not self.next_ids:
                raise AssertionError("missing fake server ID")
            return FakeVariant("(u)", (self.next_ids.pop(0),))
        if method == "CloseNotification":
            return FakeVariant("()", ())
        raise AssertionError(f"unexpected bus method: {method}")

    def emit_closed(self, notification_id, reason):
        self.callback(None, SERVICE, PATH, INTERFACE, "NotificationClosed", FakeVariant("(uu)", (notification_id, reason)), None)


GIO = SimpleNamespace(
    DBusCallFlags=SimpleNamespace(NONE=0),
    DBusSignalFlags=SimpleNamespace(NONE=0),
)


class NotificationTransportTests(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.closed = []
        self.transport = NotificationTransport(
            lambda ident, reason: self.closed.append((ident, reason)),
            connection=self.connection,
            gio=GIO,
            glib=FakeGLib,
        )

    def tearDown(self):
        self.transport.shutdown()

    def test_constructor_subscribes_without_notifying(self):
        self.assertEqual(len(self.connection.subscriptions), 1)
        args = self.connection.subscriptions[0]
        self.assertEqual(args[:5], (None, INTERFACE, "NotificationClosed", PATH, None))
        self.assertEqual(self.connection.calls, [])

    def test_initial_publish_uses_valid_notify_signature_and_urgency(self):
        ident = self.transport.publish("G2 Moderate", "Kp 5.67", urgency="critical", suppress_sound=True)
        self.assertEqual(ident, 92)
        call = self.connection.calls[-1]
        self.assertEqual(call[:4], (SERVICE, PATH, INTERFACE, "Notify"))
        self.assertEqual(call[4].signature, "(susssasa{sv}i)")
        params = call[4].unpack()
        self.assertEqual(params[:5], (APP_NAME, 0, "weather-severe-alert", "G2 Moderate", "Kp 5.67"))
        self.assertEqual(params[6]["urgency"].unpack(), 2)
        self.assertTrue(params[6]["suppress-sound"].unpack())
        self.assertEqual(params[7], -1)

    def test_replacement_reuses_same_id(self):
        first = self.transport.publish("Original", "Kp 5.67")
        self.connection.next_ids = [92]
        second = self.transport.publish("Replaced", "Kp 6.00", replace_id=first)
        self.assertEqual((first, second), (92, 92))
        self.assertEqual(self.connection.calls[-1][4].unpack()[1], 92)
        self.assertEqual(self.closed, [])

    def test_replacement_mismatch_closes_unexpected_new_id_and_fails(self):
        first = self.transport.publish("Original", "Kp 5.67")
        self.connection.next_ids = [115]
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("Replacement", "Kp 6", replace_id=first)
        self.assertEqual([c[3] for c in self.connection.calls], ["Notify", "Notify", "CloseNotification"])
        self.assertEqual(self.connection.calls[-1][4].unpack(), (115,))

    def test_dismissal_reason_2_delivered_once(self):
        ident = self.transport.publish("Test", "Test")
        self.connection.emit_closed(ident, 2)
        self.connection.emit_closed(ident, 2)
        self.assertEqual(self.closed, [(92, 2)])

    def test_expiration_and_other_close_reasons_preserved(self):
        self.transport.publish("A", "B")
        self.connection.emit_closed(92, 1)
        self.connection.next_ids = [93]
        self.transport.publish("C", "D")
        self.connection.emit_closed(93, 4)
        self.assertEqual(self.closed, [(92, 1), (93, 4)])

    def test_foreign_notification_close_is_ignored(self):
        self.transport.publish("A", "B")
        self.connection.emit_closed(1234, 2)
        self.assertEqual(self.closed, [])

    def test_close_only_owned_id(self):
        with self.assertRaises(ValueError):
            self.transport.close(92)
        self.transport.publish("A", "B")
        self.transport.close(92)
        self.assertEqual(self.connection.calls[-1][3], "CloseNotification")
        self.connection.emit_closed(92, 3)
        self.assertEqual(self.closed, [(92, 3)])

    def test_transport_errors_do_not_register_fake_ids(self):
        self.connection.fail_method = "Notify"
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("A", "B")
        self.connection.emit_closed(92, 2)
        self.assertEqual(self.closed, [])

    def test_invalid_ids_and_urgency_are_rejected_before_bus_call(self):
        for ident in (-1, 0x100000000, True):
            with self.subTest(ident=ident), self.assertRaises(ValueError):
                self.transport.publish("A", "B", replace_id=ident)
        with self.assertRaises(ValueError):
            self.transport.publish("A", "B", urgency="urgent")
        with self.assertRaises(ValueError):
            self.transport.publish("A", "B", replace_id=10)
        self.assertEqual(self.connection.calls, [])

    def test_shutdown_unsubscribes_without_closing_notification(self):
        self.transport.publish("A", "B")
        self.transport.shutdown()
        self.transport.shutdown()
        self.assertEqual(self.connection.unsubscriptions, [17])
        self.assertEqual([c[3] for c in self.connection.calls], ["Notify"])
        self.connection.emit_closed(92, 2)
        self.assertEqual(self.closed, [])
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("A", "B")


if __name__ == "__main__":
    unittest.main()
