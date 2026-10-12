"""Offline I2 notification lifecycle; no XFCE messages, NOAA, or operator files."""

from __future__ import annotations

import os
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from space_weather_monitor.alert_engine import AlertEngine
from space_weather_monitor.config import DEFAULT_CONFIG, default_state, load_state, save_state
from space_weather_monitor.models import AlertEvent, KpObservation, OfficialAlert, SpaceWeatherSnapshot
from space_weather_monitor.notifiers import Notifier
from space_weather_monitor.notification_transport import (
    NotificationOwnerChangedBeforePublish, NotificationTransportError,
)

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)


def observed(kp, *, provisional=False, hold=None, alerts=()):
    return SpaceWeatherSnapshot(
        fetched_at_utc=NOW,
        kp=KpObservation(
            NOW, kp, str(kp), int(kp),
            source_kind="minute_only" if provisional else "three_hour_current_estimated",
            source_label="isolated NOAA authority fixture",
        ),
        hold_kp_class=hold,
        alerts=list(alerts),
    )


class FakeTransport:
    instances = []

    def __init__(self, callback, *, on_owner_changed=None):
        self.callback = callback
        self.owner_changed = on_owner_changed
        self.id = 90
        self.published = []
        self.closed = []
        self.fail_publish = False
        self.fail_close = False
        self.did_shutdown = False
        self.instances.append(self)

    def publish(self, title, body, *, urgency, replace_id=0):
        if self.fail_publish:
            raise NotificationTransportError("injected timeout")
        assert replace_id in (0, self.id)
        self.published.append((title, body, urgency, replace_id))
        return self.id

    def close(self, ident):
        if self.fail_close:
            raise NotificationTransportError("injected close failure")
        self.closed.append(ident)

    def emit(self, reason):
        self.callback(self.id, reason)

    def restart_daemon(self):
        self.owner_changed(":1.1", ":1.2")

    def shutdown(self):
        self.did_shutdown = True


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        FakeTransport.instances.clear()
        self.patcher = patch("space_weather_monitor.notifiers.NotificationTransport", FakeTransport)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.state = default_state()
        self.config = deepcopy(DEFAULT_CONFIG)
        self.config.update(notification_threshold=5.0, repeat_minutes=15, speech_enabled=False)
        self.engine = AlertEngine(self.config, self.state)
        self.notifier = Notifier(self.config, self.state)
        self.addCleanup(self.notifier.shutdown)

    def step(self, kp, minute, *, provisional=False, hold=None):
        events = self.engine.update(observed(kp, provisional=provisional, hold=hold),
                                    NOW + timedelta(minutes=minute))
        errors = self.notifier.sync_episode()
        for event in events:
            errors.extend(self.notifier.deliver(event, now=NOW + timedelta(minutes=minute)))
        return events, errors

    def test_initial_delivery_and_repeat_replace_same_id(self):
        self.step(5.0, 0)
        self.step(5.33, 15)
        transport = FakeTransport.instances[0]
        self.assertEqual([item[-1] for item in transport.published], [0, 90])
        self.assertEqual(self.state["channels"]["notification"]["highest_notified_class"], 5)

    def test_dismissal_persists_and_repeat_is_suppressed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            self.notifier.set_acknowledgment_callback(lambda: save_state(self.state))
            self.step(5.0, 0)
            transport = FakeTransport.instances[0]
            transport.emit(2)
            self.assertTrue(load_state()["channels"]["notification"]["acknowledged"])
            events, _ = self.step(5.33, 15)
            self.assertEqual(len(events), 1)  # Sound/speech event eligibility remains.
            self.assertEqual(len(transport.published), 1)
            self.assertTrue(self.state["channels"]["notification"]["acknowledged"])

    def test_immediate_escalation_after_acknowledgment(self):
        self.step(5.0, 0)
        FakeTransport.instances[0].emit(2)
        events, errors = self.step(5.67, 1)
        self.assertEqual(errors, [])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].metadata["kp_class"], 6)
        self.assertEqual(len(FakeTransport.instances[0].published), 2)
        self.assertFalse(self.state["channels"]["notification"]["acknowledged"])
        self.assertEqual(self.state["channels"]["notification"]["highest_notified_class"], 6)

    def test_previously_notified_class_does_not_realert_without_rearm(self):
        self.step(5.0, 0)
        self.step(5.67, 1)
        FakeTransport.instances[0].emit(2)
        self.step(5.0, 2)
        events, _ = self.step(5.67, 3)
        self.assertEqual(events, [])
        self.assertEqual(len(FakeTransport.instances[0].published), 2)

    def test_rearm_resets_ack_and_permits_new_episode(self):
        self.step(5.0, 0)
        FakeTransport.instances[0].emit(2)
        self.step(4.0, 1)
        self.step(4.0, 31)
        events, errors = self.step(5.0, 32)
        self.assertEqual(len(events), 1)
        self.assertEqual(errors, [])
        self.assertEqual(self.state["channels"]["notification"]["episode"], 2)
        self.assertFalse(self.state["channels"]["notification"]["acknowledged"])
        self.assertEqual(len(FakeTransport.instances[0].published), 2)

    def test_rearm_closes_unacknowledged_stale_notification(self):
        self.step(5.0, 0)
        self.step(4.0, 1)
        self.step(4.0, 31)
        self.assertEqual(FakeTransport.instances[0].closed, [90])

    def test_authoritative_hold_and_provisional_do_not_rearm(self):
        self.step(5.0, 0)
        FakeTransport.instances[0].emit(2)
        self.step(0.0, 50, provisional=True)
        self.step(4.0, 51, hold=5)
        self.step(4.0, 100, hold=5)
        self.assertTrue(self.state["channels"]["notification"]["active"])
        self.assertTrue(self.state["channels"]["notification"]["acknowledged"])

    def test_expiration_does_not_ack_and_repeat_creates_new(self):
        self.step(5.0, 0)
        FakeTransport.instances[0].emit(1)
        self.step(5.0, 15)
        self.assertEqual([x[-1] for x in FakeTransport.instances[0].published], [0, 0])

    def test_unknown_close_survives_application_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            self.notifier.set_acknowledgment_callback(lambda: save_state(self.state))
            self.step(5.0, 0)
            transport = FakeTransport.instances[0]
            transport.emit(4)
            restored = load_state()
            self.assertEqual(restored["channels"]["notification"]["delivery_uncertain_episode"], 1)
            restarted = Notifier(self.config, restored)
            self.addCleanup(restarted.shutdown)
            engine = AlertEngine(self.config, restored)
            events = engine.update(observed(5.0), NOW + timedelta(minutes=15))
            for event in events:
                self.assertEqual(restarted.deliver(event, now=NOW + timedelta(minutes=15)), [])
            self.assertEqual(len(transport.published), 1)
            self.assertEqual(len(FakeTransport.instances), 1)

    def test_uncertain_delivery_survives_restart_and_new_episode_rearms(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            self.notifier.set_acknowledgment_callback(lambda: save_state(self.state))
            self.step(5.0, 0)
            transport = FakeTransport.instances[0]
            transport.fail_publish = True
            _, errors = self.step(5.0, 15)
            self.assertTrue(errors)
            restored = load_state()
            self.assertEqual(restored["channels"]["notification"]["delivery_uncertain_episode"], 1)
            transport.fail_publish = False
            restarted = Notifier(self.config, restored)
            self.addCleanup(restarted.shutdown)
            engine = AlertEngine(self.config, restored)
            events = engine.update(observed(5.0), NOW + timedelta(minutes=30))
            for event in events:
                self.assertEqual(restarted.deliver(event, now=NOW + timedelta(minutes=30)), [])
            self.assertEqual(len(transport.published), 1)
            # The existing authoritative 30-minute below-threshold re-arm
            # clears uncertainty, allowing a later genuinely new episode.
            engine.update(observed(4.0), NOW + timedelta(minutes=31))
            engine.update(observed(4.0), NOW + timedelta(minutes=61))
            events = engine.update(observed(5.0), NOW + timedelta(minutes=62))
            self.assertEqual(restored["channels"]["notification"]["delivery_uncertain_episode"], None)
            for event in events:
                self.assertEqual(restarted.deliver(event, now=NOW + timedelta(minutes=62)), [])
            self.assertEqual(len(FakeTransport.instances), 2)

    def test_same_process_service_recovery_clears_ephemeral_failure(self):
        self.state["channels"]["notification"].update(active=True, episode=1)
        self.notifier._block_uncertain_episode(1)
        self.notifier._on_owner_changed(None, ":1.42")
        self.assertIsNone(self.state["channels"]["notification"]["delivery_uncertain_episode"])
        self.assertIsNone(self.notifier._blocked_episode)

    def test_initial_daemon_acquisition_does_not_clear_restored_uncertainty(self):
        self.state["channels"]["notification"].update(
            active=True, episode=1, delivery_uncertain_episode=1,
        )
        self.notifier._on_owner_changed(None, ":1.42")
        self.assertEqual(self.state["channels"]["notification"]["delivery_uncertain_episode"], 1)
        self.notifier._on_owner_changed(":1.42", ":1.50")
        self.assertIsNone(self.state["channels"]["notification"]["delivery_uncertain_episode"])

    def test_unknown_close_reason_blocks_same_episode(self):
        self.step(5.0, 0)
        FakeTransport.instances[0].emit(4)
        _, errors = self.step(5.0, 15)
        self.assertEqual(errors, [])
        self.assertEqual(len(FakeTransport.instances[0].published), 1)

    def test_failed_replacement_blocks_recreation(self):
        self.step(5.0, 0)
        transport = FakeTransport.instances[0]
        transport.fail_publish = True
        _, errors = self.step(5.0, 15)
        self.assertEqual(len(errors), 1)
        transport.fail_publish = False
        self.step(5.0, 30)
        self.assertEqual(len(transport.published), 1)
        self.assertEqual(self.state["channels"]["notification"]["highest_notified_class"], 5)

    def test_failed_initial_delivery_never_claims_success(self):
        # Allocate fake transport ahead of first emission by patching its class.
        class FailedTransport(FakeTransport):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.fail_publish = True
        with patch("space_weather_monitor.notifiers.NotificationTransport", FailedTransport):
            _, errors = self.step(5.0, 0)
        self.assertTrue(errors)
        self.assertIsNone(self.state["channels"]["notification"]["highest_notified_class"])

    def test_unannounced_handover_retains_immediate_escalation(self):
        self.step(5.0, 0)
        transport = FakeTransport.instances[0]
        original_publish = transport.publish
        calls = []

        def first_stale_publish(title, body, *, urgency, replace_id=0):
            calls.append(replace_id)
            # Pre-notify ownership validation detects a new daemon. The
            # old replacement is NOT sent, and the callback clears the slot.
            transport.owner_changed(":1.42", ":1.50")
            transport.publish = original_publish
            raise NotificationOwnerChangedBeforePublish("pre-notify stale ID")

        transport.publish = first_stale_publish
        _, errors = self.step(5.67, 1)
        self.assertEqual(errors, [])
        self.assertEqual(calls, [90])
        self.assertEqual([item[-1] for item in transport.published], [0, 0])
        self.assertEqual(self.state["channels"]["notification"]["highest_notified_class"], 6)
        self.assertIsNone(self.notifier._blocked_episode)

    def test_notification_daemon_restart_invalidates_old_slot(self):
        self.step(5.0, 0)
        transport = FakeTransport.instances[0]
        transport.restart_daemon()
        self.step(5.0, 15)
        self.assertEqual([x[-1] for x in transport.published], [0, 0])

    def test_shutdown_closes_slot_and_unsubscribes(self):
        self.step(5.0, 0)
        transport = FakeTransport.instances[0]
        self.notifier.shutdown()
        self.assertEqual(transport.closed, [90])
        self.assertTrue(transport.did_shutdown)

    def test_muted_delivery_does_not_claim_notified_class(self):
        self.state["muted_until"] = (NOW + timedelta(minutes=20)).isoformat()
        self.step(5.0, 0)
        self.assertEqual(FakeTransport.instances, [])
        self.assertIsNone(self.state["channels"]["notification"]["highest_notified_class"])

    def test_sound_still_plays_on_suppressed_desktop_repeat(self):
        self.config["sound_enabled"] = True
        with patch.object(self.notifier, "_sound", return_value=None) as sound:
            self.step(5.67, 0)
            FakeTransport.instances[0].emit(2)
            self.step(5.67, 15)
            self.assertEqual(sound.call_count, 2)
            self.assertEqual(len(FakeTransport.instances[0].published), 1)

    def test_official_message_and_manual_test_still_use_legacy_notifier(self):
        with patch.object(self.notifier, "_notify", return_value=None) as send:
            for kind in ("official_alert", "test"):
                errors = self.notifier.deliver(AlertEvent(kind, "title", "body"), now=NOW)
                self.assertEqual(errors, [])
            self.assertEqual(send.call_count, 2)
            self.assertEqual(FakeTransport.instances, [])

    def test_backward_compatible_state_roundtrip_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            state = default_state()
            state["channels"]["notification"].update(
                active=True, episode=6, highest_notified_class=7, acknowledged=True,
            )
            save_state(state)
            persisted = load_state()
            self.assertEqual(persisted["channels"]["notification"]["episode"], 6)
            self.assertTrue(persisted["channels"]["notification"]["acknowledged"])
            self.assertEqual(persisted["channels"]["notification"]["highest_notified_class"], 7)
            persisted["channels"]["notification"]["acknowledged"] = "false"
            save_state(persisted)
            self.assertFalse(load_state()["channels"]["notification"]["acknowledged"])

    def test_persistence_failure_does_not_clear_in_memory_acknowledgment(self):
        def failure():
            raise OSError("disk unavailable")
        self.notifier.set_acknowledgment_callback(failure)
        self.step(5.0, 0)
        # Callback exceptions are isolated by the transport; the flag stays true.
        try:
            FakeTransport.instances[0].emit(2)
        except OSError:
            pass
        self.assertTrue(self.state["channels"]["notification"]["acknowledged"])
        self.step(5.0, 15)
        self.assertEqual(len(FakeTransport.instances[0].published), 1)


if __name__ == "__main__":
    unittest.main()
