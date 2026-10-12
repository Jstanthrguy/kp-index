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
    NotificationOwnerChangedBeforePublish,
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
        self.owner_callback = None
        self.owner = ":1.42"
        self.fail_method = None

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)
        if args[2] == "NotificationClosed":
            self.callback = args[6]
            return 17
        self.owner_callback = args[6]
        return 18

    def signal_unsubscribe(self, token):
        self.unsubscriptions.append(token)

    def call_sync(self, dest, path, iface, method, arguments, reply_type, flags, timeout, cancellable):
        self.calls.append((dest, path, iface, method, arguments, reply_type, flags, timeout, cancellable))
        if method == self.fail_method:
            raise RuntimeError("injected D-Bus failure")
        if method == "GetNameOwner":
            if self.owner is None:
                raise RuntimeError("name is not owned")
            return FakeVariant("(s)", (self.owner,))
        if method == "Notify":
            if not self.next_ids:
                raise AssertionError("missing fake server ID")
            return FakeVariant("(u)", (self.next_ids.pop(0),))
        if method == "CloseNotification":
            return FakeVariant("()", ())
        raise AssertionError(f"unexpected bus method: {method}")

    def emit_closed(self, notification_id, reason):
        self.callback(None, self.owner, PATH, INTERFACE, "NotificationClosed", FakeVariant("(uu)", (notification_id, reason)), None)

    def change_owner(self, new_owner):
        old_owner = self.owner
        self.owner = new_owner
        self.owner_callback(None, ":1.0", "/org/freedesktop/DBus",
                            "org.freedesktop.DBus", "NameOwnerChanged",
                            FakeVariant("(sss)", (SERVICE, old_owner or "", new_owner or "")), None)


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
        self.assertEqual(len(self.connection.subscriptions), 2)
        args = self.connection.subscriptions[0]
        self.assertEqual(args[:5], (None, INTERFACE, "NotificationClosed", PATH, None))
        self.assertEqual(self.connection.calls, [])

    def test_initial_publish_uses_valid_notify_signature_and_urgency(self):
        ident = self.transport.publish("G2 Moderate", "Kp 5.67", urgency="critical", suppress_sound=True)
        self.assertEqual(ident, 92)
        call = next(c for c in self.connection.calls if c[3] == "Notify")
        self.assertEqual(call[:4], (":1.42", PATH, INTERFACE, "Notify"))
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
        self.assertEqual([c for c in self.connection.calls if c[3] == "Notify"][-1][4].unpack()[1], 92)
        self.assertEqual(self.closed, [])

    def test_replacement_mismatch_closes_unexpected_new_id_and_fails(self):
        first = self.transport.publish("Original", "Kp 5.67")
        self.connection.next_ids = [115]
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("Replacement", "Kp 6", replace_id=first)
        self.assertEqual(
            [c[3] for c in self.connection.calls if c[3] != "GetNameOwner"],
            ["Notify", "Notify", "CloseNotification"],
        )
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

    def test_old_daemon_signal_is_ignored_after_owner_change(self):
        self.transport.publish("A", "B")
        self.connection.change_owner(":1.50")
        self.connection.callback(None, ":1.42", PATH, INTERFACE,
                                 "NotificationClosed", FakeVariant("(uu)", (92, 2)), None)
        self.assertEqual(self.closed, [])
        self.connection.next_ids = [93]
        self.transport.publish("C", "D")
        self.connection.emit_closed(93, 2)
        self.assertEqual(self.closed, [(93, 2)])

    def test_recycled_id_is_rejected_after_close(self):
        self.transport.publish("A", "B")
        self.connection.emit_closed(92, 2)
        self.connection.next_ids = [92]
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("C", "D")
        self.assertEqual(self.connection.calls[-3][3], "Notify")
        self.assertEqual(self.connection.calls[-1][3], "CloseNotification")

    def test_owner_lost_refuses_delivery(self):
        self.connection.owner = None
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("A", "B")
        self.assertEqual(self.closed, [])

    def test_close_uses_unique_daemon_owner_not_transferable_service_name(self):
        notification_id = self.transport.publish("A", "B")
        self.transport.close(notification_id)
        close_calls = [c for c in self.connection.calls if c[3] == "CloseNotification"]
        self.assertEqual(len(close_calls), 1)
        self.assertEqual(close_calls[0][0], ":1.42")
        self.assertNotEqual(close_calls[0][0], SERVICE)

    def test_delayed_owner_signal_rejects_replacement_before_notify(self):
        old_id = self.transport.publish("A", "B")
        self.connection.owner = ":1.50"  # signal has not arrived yet
        with self.assertRaises(NotificationOwnerChangedBeforePublish):
            self.transport.publish("C", "D", replace_id=old_id)
        self.assertEqual(
            len([c for c in self.connection.calls if c[3] == "Notify"]), 1
        )
        self.assertEqual(self.transport._owned_ids, set())
        self.connection.next_ids = [93]
        self.assertEqual(self.transport.publish("C", "D"), 93)

    def test_handover_before_notify_cannot_target_new_daemon(self):
        original_id = self.transport.publish("A", "B")
        original_call_sync = self.connection.call_sync
        deliveries = []

        def handover_just_before_send(*args):
            if args[3] == "Notify" and args[4].unpack()[1] == original_id:
                self.connection.owner = ":1.50"  # No signal delivered yet.
                deliveries.append((args[0], self.connection.owner))
            return original_call_sync(*args)

        self.connection.call_sync = handover_just_before_send
        self.connection.next_ids = [92]
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("Replacement", "B", replace_id=original_id)
        # The request was sent only to the old unique owner. It could not
        # replace ID 92 in the new daemon, even if that ID was reused there.
        self.assertEqual(deliveries, [(":1.42", ":1.50")])
        self.assertEqual(self.transport._owned_ids, set())

    def test_handover_signal_during_notify_cannot_accept_stale_id(self):
        original_id = self.transport.publish("A", "B")
        original_call_sync = self.connection.call_sync
        deliveries = []

        def handover_during_send(*args):
            if args[3] == "Notify" and args[4].unpack()[1] == original_id:
                deliveries.append(args[0])
                self.connection.change_owner(":1.50")
            return original_call_sync(*args)

        self.connection.call_sync = handover_during_send
        self.connection.next_ids = [92]
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("Replacement", "B", replace_id=original_id)
        self.assertEqual(deliveries, [":1.42"])
        self.assertEqual(self.transport._owned_ids, set())

    def test_unannounced_owner_handover_refuses_stale_close(self):
        notification_id = self.transport.publish("A", "B")
        # Simulate a handover before its asynchronous NameOwnerChanged signal.
        self.connection.owner = ":1.50"
        with self.assertRaises(NotificationTransportError):
            self.transport.close(notification_id)
        self.assertEqual(
            [c for c in self.connection.calls if c[3] == "CloseNotification"],
            [],
        )

    def test_service_recovery_notifies_callback_after_owner_gap(self):
        connection = FakeConnection()
        changes = []
        transport = NotificationTransport(
            lambda *_args: None,
            on_owner_changed=lambda old, new: changes.append((old, new)),
            connection=connection,
            gio=GIO,
            glib=FakeGLib,
        )
        try:
            transport.publish("A", "B")
            connection.change_owner("")
            connection.change_owner(":1.50")
            self.assertEqual(
                changes[-2:],
                [(":1.42", None), (None, ":1.50")],
            )
        finally:
            transport.shutdown()

    def test_shutdown_unsubscribes_without_closing_notification(self):
        self.transport.publish("A", "B")
        self.transport.shutdown()
        self.transport.shutdown()
        self.assertEqual(self.connection.unsubscriptions, [17, 18])
        self.assertEqual([c[3] for c in self.connection.calls if c[3] != "GetNameOwner"], ["Notify"])
        self.connection.emit_closed(92, 2)
        self.assertEqual(self.closed, [])
        with self.assertRaises(NotificationTransportError):
            self.transport.publish("A", "B")


if __name__ == "__main__":
    unittest.main()
