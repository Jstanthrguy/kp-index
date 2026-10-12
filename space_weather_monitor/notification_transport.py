"""Desktop notification D-Bus transport, without alert-policy ownership.

This transport has no NOAA client, storage, scheduling, or alert decisions.
Construction subscribes to close events but never creates a notification.
The caller must invoke publish() explicitly and handle persistence separately.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

SERVICE = "org.freedesktop.Notifications"
DBUS_SERVICE = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
PATH = "/org/freedesktop/Notifications"
INTERFACE = SERVICE
APP_NAME = "Space Weather Monitor"

_URGENCY = {"low": 0, "normal": 1, "critical": 2}
_UINT32_MAX = (1 << 32) - 1
_LOG = logging.getLogger(__name__)


class NotificationTransportError(RuntimeError):
    """Notification-server operation failed or violated replacement identity."""


class NotificationOwnerChangedBeforePublish(NotificationTransportError):
    """Stale replacement ID was refused before sending a Notify request."""


class NotificationTransport:
    """Own only D-Bus notification IDs created by this transport instance.

    on_closed(notification_id, reason) runs from the GLib main context.
    Desktop-session IDs are transient and must never be persisted as episode
    identity or used to infer a previous application's acknowledgments.
    """

    def __init__(
        self,
        on_closed: Callable[[int, int], None],
        *,
        on_owner_changed: Callable[[str | None, str | None], None] | None = None,
        connection: Any | None = None,
        gio: Any | None = None,
        glib: Any | None = None,
    ) -> None:
        if gio is None or glib is None:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib

            gio = gio if gio is not None else Gio
            glib = glib if glib is not None else GLib

        self._gio = gio
        self._glib = glib
        self._on_closed = on_closed
        self._on_owner_changed = on_owner_changed
        self._owner: str | None = None
        self._connection = connection if connection is not None else gio.bus_get_sync(
            gio.BusType.SESSION, None
        )
        self._owned_ids: set[int] = set()
        self._retired_ids: set[int] = set()
        self._closed = False
        self._subscription_id = self._connection.signal_subscribe(
            None,  # Matching the successfully tested XFCE session signal path.
            INTERFACE,
            "NotificationClosed",
            PATH,
            None,
            gio.DBusSignalFlags.NONE,
            self._handle_closed,
            None,
        )
        self._owner_subscription_id = self._connection.signal_subscribe(
            DBUS_SERVICE, DBUS_SERVICE, "NameOwnerChanged", DBUS_PATH,
            SERVICE, gio.DBusSignalFlags.NONE, self._handle_owner_change, None,
        )

    def publish(
        self,
        title: str,
        body: str,
        *,
        urgency: str = "normal",
        replace_id: int = 0,
        icon: str = "weather-severe-alert",
        expire_timeout_ms: int = -1,
        suppress_sound: bool = False,
    ) -> int:
        """Create or replace exactly one known notification; return its ID.

        A replacement that returns a different ID is rejected. The newly
        created ID is closed best-effort rather than permitting a second slot.
        Callers must use replace_id=0 if a new notification is intended.
        """
        self._require_open()
        if urgency not in _URGENCY:
            raise ValueError(f"invalid notification urgency: {urgency!r}")
        self._check_uint32(replace_id)
        if replace_id and replace_id not in self._owned_ids:
            raise ValueError("replacement ID is not owned by this transport")
        if not isinstance(expire_timeout_ms, int) or isinstance(expire_timeout_ms, bool):
            raise ValueError("expiration timeout must be an integer")
        if not -(1 << 31) <= expire_timeout_ms < (1 << 31):
            raise ValueError("expiration timeout exceeds signed 32-bit range")
        self._refresh_owner()
        if replace_id and replace_id not in self._owned_ids:
            # GetNameOwner detected a new daemon before any Notify call.
            # The caller may safely initiate a fresh slot in this new epoch.
            raise NotificationOwnerChangedBeforePublish(
                "replacement ownership was invalidated before publish"
            )

        hints = {"urgency": self._glib.Variant("y", _URGENCY[urgency])}
        if suppress_sound:
            hints["suppress-sound"] = self._glib.Variant("b", True)
        args = self._glib.Variant(
            "(susssasa{sv}i)",
            (APP_NAME, replace_id, icon, title, body, [], hints, expire_timeout_ms),
        )
        # Address the specific daemon that passed ownership validation. The
        # well-known name can change owners between GetNameOwner and Notify;
        # using it could replace a different daemon's unrelated notification.
        owner_before = self._owner
        if owner_before is None:
            raise NotificationTransportError("notification service owner unavailable")
        try:
            reply = self._connection.call_sync(
                owner_before,
                PATH,
                INTERFACE,
                "Notify",
                args,
                self._glib.VariantType.new("(u)"),
                self._gio.DBusCallFlags.NONE,
                5000,
                None,
            )
            new_id, = reply.unpack()
        except Exception as exc:
            raise NotificationTransportError("notification create/replace failed") from exc

        # A daemon handover while Notify is in flight makes the returned ID
        # unsuitable as an owned notification, even if numerically unchanged.
        try:
            self._refresh_owner()
        except NotificationTransportError:
            self._owned_ids.clear()
            raise
        if self._owner != owner_before:
            raise NotificationTransportError("notification service changed during publish")
        if not isinstance(new_id, int) or not 1 <= new_id <= _UINT32_MAX:
            raise NotificationTransportError("notification server returned an invalid ID")
        if not replace_id and new_id in self._retired_ids:
            # Never recycle an ID with potentially delayed close signals in
            # the same daemon epoch. D-Bus close signals carry no generation.
            try:
                self._close_on_bus(new_id)
            except Exception:
                _LOG.exception("could not close recycled notification ID")
            raise NotificationTransportError("notification server recycled an unsafe ID")
        if replace_id and new_id != replace_id:
            # The server may have lost the old ID (expiration or daemon reset).
            # Do not silently create a second persistent popup.
            try:
                self._close_on_bus(new_id)
            except Exception:
                _LOG.exception("could not close unexpected replacement notification")
            raise NotificationTransportError("replacement returned a different notification ID")

        self._owned_ids.add(new_id)
        return new_id

    def close(self, notification_id: int) -> None:
        """Request closure only for a notification owned by this transport."""
        self._require_open()
        self._check_uint32(notification_id)
        if notification_id not in self._owned_ids:
            raise ValueError("notification ID is not owned by this transport")
        # Owner-change signals can be delayed. Revalidate before any close so
        # an ID from the old daemon cannot address an unrelated new bubble.
        self._refresh_owner()
        if notification_id not in self._owned_ids:
            raise NotificationTransportError("notification ownership invalidated before close")
        self._close_on_bus(notification_id)
        self._retired_ids.add(notification_id)
        # Ownership is cleared on NotificationClosed, not on the request.

    def shutdown(self) -> None:
        """Stop listening; do not dismiss an operator's existing popups."""
        if self._closed:
            return
        self._closed = True
        self._connection.signal_unsubscribe(self._subscription_id)
        self._connection.signal_unsubscribe(self._owner_subscription_id)
        self._owned_ids.clear()
        self._retired_ids.clear()

    def _handle_closed(
        self,
        _connection: Any,
        sender: str,
        _path: str,
        _interface: str,
        _signal: str,
        parameters: Any,
        _user_data: Any,
    ) -> None:
        if self._closed or sender != self._owner:
            return
        try:
            notification_id, reason = parameters.unpack()
        except (TypeError, ValueError):
            _LOG.warning("ignoring malformed NotificationClosed signal")
            return
        if notification_id not in self._owned_ids:
            return
        self._owned_ids.remove(notification_id)
        self._retired_ids.add(notification_id)
        try:
            self._on_closed(int(notification_id), int(reason))
        except Exception:
            _LOG.exception("notification close callback raised")

    def _refresh_owner(self) -> None:
        try:
            reply = self._connection.call_sync(
                DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE, "GetNameOwner",
                self._glib.Variant("(s)", (SERVICE,)),
                self._glib.VariantType.new("(s)"),
                self._gio.DBusCallFlags.NONE, 5000, None,
            )
            (new_owner,) = reply.unpack()
            if not isinstance(new_owner, str) or not new_owner.startswith(":"):
                raise ValueError("invalid D-Bus unique owner")
        except Exception as exc:
            self._change_owner(None)
            raise NotificationTransportError("notification service owner unavailable") from exc
        self._change_owner(new_owner)

    def _change_owner(self, new_owner: str | None) -> None:
        old_owner = self._owner
        if new_owner == old_owner:
            return
        self._owner = new_owner
        self._owned_ids.clear()
        self._retired_ids.clear()
        if self._on_owner_changed:
            # Also report service reacquisition (None -> unique owner). A
            # caller blocked during an outage must be able to recover safely.
            try:
                self._on_owner_changed(old_owner, new_owner)
            except Exception:
                _LOG.exception("notification owner callback raised")

    def _handle_owner_change(
        self, _connection: Any, _sender: str, _path: str,
        _interface: str, _signal: str, parameters: Any, _user_data: Any,
    ) -> None:
        if self._closed:
            return
        try:
            name, _old, new_owner = parameters.unpack()
        except (TypeError, ValueError):
            return
        if name == SERVICE:
            self._change_owner(new_owner or None)

    def _close_on_bus(self, notification_id: int) -> None:
        # Address the unique owner, not the transferable well-known name.
        # Even if XFCE restarts after our ownership check, D-Bus cannot route
        # this close to a different notification daemon.
        owner = self._owner
        if owner is None:
            raise NotificationTransportError("notification service owner unavailable")
        try:
            self._connection.call_sync(
                owner,
                PATH,
                INTERFACE,
                "CloseNotification",
                self._glib.Variant("(u)", (notification_id,)),
                None,
                self._gio.DBusCallFlags.NONE,
                5000,
                None,
            )
        except Exception as exc:
            raise NotificationTransportError("notification close failed") from exc

    def _require_open(self) -> None:
        if self._closed:
            raise NotificationTransportError("notification transport is shut down")

    @staticmethod
    def _check_uint32(value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _UINT32_MAX:
            raise ValueError("notification ID must be an unsigned 32-bit integer")
