from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from space_weather_monitor.alert_engine import AlertEngine
from space_weather_monitor.config import DEFAULT_CONFIG, default_state
from space_weather_monitor.models import AlertEvent, KpObservation, OfficialAlert, SpaceWeatherSnapshot

UTC = timezone.utc
NOW = datetime(2026, 8, 2, 17, 15, tzinfo=UTC)


def snapshot(kp: float, alerts=None, source_kind="three_hour_current_estimated", hold_kp_class=None):
    return SpaceWeatherSnapshot(
        fetched_at_utc=NOW,
        kp=KpObservation(
            NOW,
            kp,
            str(kp),
            int(kp),
            source_kind=source_kind,
            source_label="test NOAA three-hour authority",
            period_hours=3 if source_kind != "minute_only" else None,
        ),
        hold_kp_class=hold_kp_class,
        alerts=alerts or [],
    )


class AlertEngineTests(unittest.TestCase):
    def config(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["speech_enabled"] = True
        config["notification_threshold"] = 5.0
        config["speech_threshold"] = 6.0
        config["official_message_speech"] = True
        config["rearm_below_minutes"] = 30
        return config

    def test_notification_crossing_only_once(self):
        engine = AlertEngine(self.config(), default_state())
        first = engine.update(snapshot(5.0), NOW)
        second = engine.update(snapshot(5.33), NOW + timedelta(minutes=1))
        self.assertEqual(len(first), 1)
        self.assertTrue(first[0].allow_notification)
        self.assertEqual(second, [])

    def test_noaa_third_step_maps_to_integer_threshold(self):
        engine = AlertEngine(self.config(), default_state())
        events = engine.update(snapshot(4.67), NOW)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].metadata["kp_class"], 5)

    def test_speech_threshold_can_cross_at_5_67(self):
        engine = AlertEngine(self.config(), default_state())
        engine.update(snapshot(5.0), NOW)
        events = engine.update(snapshot(5.67), NOW + timedelta(minutes=5))
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].allow_speech)
        self.assertEqual(events[0].metadata["kp_class"], 6)

    def test_coalesced_spoken_alert_omits_configuration_details(self):
        config = self.config()
        config["notification_threshold"] = 5.0
        config["speech_threshold"] = 5.0
        engine = AlertEngine(config, default_state())

        events = engine.update(snapshot(5.0), NOW)

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event.kind, "kp_combined")
        self.assertTrue(event.allow_notification)
        self.assertTrue(event.allow_speech)
        self.assertEqual(
            event.body,
            "Planetary Kp is 5.00 (Kp class 5) from test NOAA three-hour authority.",
        )
        self.assertNotIn("configured", event.body.lower())
        self.assertEqual(event.metadata["threshold"], 5.0)

    def test_provisional_minute_value_does_not_trigger_or_rearm(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        engine.update(snapshot(5.0), NOW)
        provisional_events = engine.update(snapshot(0.0, source_kind="minute_only"), NOW + timedelta(minutes=45))
        self.assertEqual(provisional_events, [])
        self.assertTrue(state["channels"]["notification"]["active"])


    def test_authoritative_hold_blocks_rearm_but_not_later_crossing(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        engine.update(snapshot(5.0), NOW)
        engine.update(snapshot(4.0, hold_kp_class=5), NOW + timedelta(minutes=1))
        engine.update(snapshot(4.0, hold_kp_class=5), NOW + timedelta(minutes=45))
        self.assertTrue(state["channels"]["notification"]["active"])
        engine.update(snapshot(4.0), NOW + timedelta(minutes=46))
        engine.update(snapshot(4.0), NOW + timedelta(minutes=77))
        self.assertFalse(state["channels"]["notification"]["active"])
        events = engine.update(snapshot(5.0), NOW + timedelta(minutes=78))
        self.assertEqual(len(events), 1)

    def test_rearms_after_authoritative_recovery_period(self):
        engine = AlertEngine(self.config(), default_state())
        engine.update(snapshot(5.0), NOW)
        engine.update(snapshot(4.0), NOW + timedelta(minutes=1))
        engine.update(snapshot(4.0), NOW + timedelta(minutes=31))
        events = engine.update(snapshot(5.0), NOW + timedelta(minutes=32))
        self.assertEqual(len(events), 1)

    def test_existing_official_alerts_are_baselined(self):
        alert = OfficialAlert("K05A", NOW, "ALERT: Geomagnetic K-index of 5", "body", "G1")
        engine = AlertEngine(self.config(), default_state())
        first = engine.update(snapshot(3.0, [alert]), NOW)
        second = engine.update(snapshot(3.0, [alert]), NOW + timedelta(minutes=1))
        self.assertEqual(first, [])
        self.assertEqual(second, [])

    def test_new_official_alert_notifies(self):
        engine = AlertEngine(self.config(), default_state())
        engine.update(snapshot(3.0), NOW)
        alert = OfficialAlert("K05A", NOW + timedelta(minutes=1), "ALERT: Geomagnetic K-index of 5", "body", "G1")
        events = engine.update(snapshot(3.0, [alert]), NOW + timedelta(minutes=1))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "official_alert")
        self.assertTrue(events[0].allow_speech)


    def test_escalation_ignores_repeat_timer_after_successful_notification(self):
        config = self.config()
        config["repeat_minutes"] = 15
        state = default_state()
        engine = AlertEngine(config, state)
        engine.update(snapshot(5.0), NOW)
        state["channels"]["notification"]["highest_notified_class"] = 5
        events = engine.update(snapshot(5.67), NOW + timedelta(minutes=1))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].metadata["kp_class"], 6)

    def test_escalation_not_duplicated_on_next_poll_without_delivery(self):
        config = self.config()
        config["repeat_minutes"] = 15
        state = default_state()
        engine = AlertEngine(config, state)
        engine.update(snapshot(5.0), NOW)
        state["channels"]["notification"]["highest_notified_class"] = 5
        engine.update(snapshot(5.67), NOW + timedelta(minutes=1))
        self.assertEqual(engine.update(snapshot(5.67), NOW + timedelta(minutes=2)), [])

    def test_authoritative_new_episode_resets_acknowledgment(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        engine.update(snapshot(5.0), NOW)
        channel = state["channels"]["notification"]
        channel["acknowledged"] = True
        channel["highest_notified_class"] = 5
        engine.update(snapshot(4.0), NOW + timedelta(minutes=1))
        engine.update(snapshot(4.0), NOW + timedelta(minutes=31))
        engine.update(snapshot(5.0), NOW + timedelta(minutes=32))
        self.assertEqual(channel["episode"], 2)
        self.assertFalse(channel["acknowledged"])
        self.assertIsNone(channel["highest_notified_class"])

    def test_provisional_high_class_never_escalates(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        engine.update(snapshot(5.0), NOW)
        state["channels"]["notification"]["highest_notified_class"] = 5
        self.assertEqual(engine.update(snapshot(8.0, source_kind="minute_only"), NOW + timedelta(minutes=1)), [])


    def official(self, minute=0, product="K05A"):
        return OfficialAlert(product, NOW + timedelta(minutes=minute),
                             "ALERT: Geomagnetic K-index of 5", "body", "G1")

    def test_failed_first_feed_does_not_establish_official_baseline(self):
        for source in ("alerts", "client"):
            with self.subTest(source=source):
                state = default_state()
                engine = AlertEngine(self.config(), state)
                failed = snapshot(3.0, [self.official()])
                failed.errors[source] = "unavailable"
                self.assertEqual(engine.update(failed, NOW), [])
                self.assertTrue(state["initialized"])
                self.assertEqual(state["seen_alert_keys"], [])
                self.assertEqual(engine.update(snapshot(3.0, [self.official()]), NOW), [])
                self.assertEqual(state["seen_alert_keys"], [self.official().key])
                events = engine.update(snapshot(3.0, [self.official(1)]), NOW)
                self.assertEqual([e.metadata["key"] for e in events], [self.official(1).key])

    def test_restart_baselines_first_valid_feed_despite_persisted_initialized(self):
        state = default_state()
        state["initialized"] = True
        state["seen_alert_keys"] = [self.official().key]
        engine = AlertEngine(self.config(), state)
        self.assertEqual(engine.update(snapshot(3.0, [self.official(1), self.official()]), NOW), [])
        self.assertEqual(state["seen_alert_keys"], [self.official().key, self.official(1).key])
        events = engine.update(snapshot(3.0, [self.official(2)]), NOW)
        self.assertEqual([e.metadata["key"] for e in events], [self.official(2).key])

    def test_valid_empty_official_feed_without_kp_establishes_baseline(self):
        engine = AlertEngine(self.config(), default_state())
        empty = SpaceWeatherSnapshot(fetched_at_utc=NOW, errors={"kp": "unavailable"})
        self.assertEqual(engine.update(empty, NOW), [])
        events = engine.update(snapshot(3.0, [self.official()]), NOW)
        self.assertEqual([e.kind for e in events], ["official_alert"])

    def test_failed_feed_after_baseline_neither_recognizes_nor_resets(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        engine.update(snapshot(3.0), NOW)
        failed = snapshot(3.0, [self.official()])
        failed.errors["alerts"] = "unavailable"
        self.assertEqual(engine.update(failed, NOW), [])
        self.assertEqual(state["seen_alert_keys"], [])
        events = engine.update(snapshot(3.0, [self.official()]), NOW)
        self.assertEqual([e.metadata["key"] for e in events], [self.official().key])

    def test_same_feed_duplicates_recognized_once_on_baseline_and_delivery(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        old, new = self.official(), self.official(1)
        self.assertEqual(engine.update(snapshot(3.0, [old, old]), NOW), [])
        self.assertEqual(state["seen_alert_keys"], [old.key])
        events = engine.update(snapshot(3.0, [new, old, new, old]), NOW)
        self.assertEqual([e.metadata["key"] for e in events], [new.key])
        self.assertEqual(state["seen_alert_keys"], [old.key, new.key])
        self.assertEqual(engine.update(snapshot(3.0, [new, old]), NOW), [])

    def test_distinct_product_and_issue_keys_preserve_order_and_retention(self):
        config = self.config()
        config["retained_alert_keys"] = 10
        state = default_state()
        engine = AlertEngine(config, state)
        engine.update(snapshot(3.0), NOW)
        alerts = [self.official(i) for i in range(11)] + [self.official(11, "K06A")]
        events = engine.update(snapshot(3.0, list(reversed(alerts))), NOW)
        self.assertEqual([e.metadata["key"] for e in events], [a.key for a in alerts])
        self.assertEqual(state["seen_alert_keys"], [a.key for a in alerts[-10:]])

    def test_official_events_never_coalesce(self):
        events = [AlertEvent("official_alert", "NOAA", a.headline,
                             allow_speech=True, metadata={"key": a.key})
                  for a in (self.official(), self.official(1))]
        self.assertEqual(AlertEngine._coalesce(events), events)

    def test_coalesce_only_kp_pair_preserves_other_events(self):
        n = AlertEvent("kp_notification", "Kp", "Kp", allow_speech=False,
                       metadata={"kp": 6, "kp_class": 6})
        s = AlertEvent("kp_speech", "Kp", "Kp", allow_notification=False,
                       allow_speech=True, metadata={"kp": 6, "kp_class": 6})
        official = AlertEvent("official_alert", "NOAA", "message", allow_speech=True,
                              metadata={"key": self.official().key})
        result = AlertEngine._coalesce([n, official, s])
        self.assertEqual([e.kind for e in result], ["kp_combined", "official_alert"])
        self.assertIs(result[1], official)
        self.assertEqual(result[0].metadata, n.metadata)

    def test_kp_and_official_recognition_in_one_refresh_remain_distinct(self):
        engine = AlertEngine(self.config(), default_state())
        engine.update(snapshot(3.0), NOW)
        first, second = self.official(), self.official(1)
        events = engine.update(snapshot(6.0, [second, first]), NOW)
        self.assertEqual([e.kind for e in events],
                         ["kp_combined", "official_alert", "official_alert"])
        self.assertEqual([e.metadata["key"] for e in events[1:]], [first.key, second.key])

    def test_failed_official_feed_does_not_suppress_kp_startup(self):
        state = default_state()
        engine = AlertEngine(self.config(), state)
        failed = snapshot(6.0)
        failed.errors["alerts"] = "unavailable"
        events = engine.update(failed, NOW)
        self.assertEqual([e.kind for e in events], ["kp_combined"])
        self.assertEqual(state["channels"]["notification"]["episode"], 1)
        self.assertEqual(engine.update(snapshot(6.0, [self.official()]), NOW), [])



if __name__ == "__main__":
    unittest.main()
