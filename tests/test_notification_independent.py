"""Offline qualification of independent notification authority."""
from dataclasses import FrozenInstanceError, replace
import unittest

from space_weather_monitor.notification_async_transport import (
    Exposure, NotificationRequest, Operation, ReplyKind, Stage, Status,
    TransactionId, TransactionResult, WireReply, WireStamp,
)
from space_weather_monitor.notification_independent import (
    IndependentKind, IndependentOutcome, IndependentPublication, independent_origin,
)
from space_weather_monitor.notification_ownership import (
    BusBinding, IndependentStatus, NotificationOwnership, OwnerEvidence, OwnerStatus,
)
from space_weather_monitor.notification_signal_ingress import CloseEvidence


class IndependentTests(unittest.TestCase):
    def setUp(self):
        self.binding = BusBinding("session", 1, "a" * 32, ":1.100")
        self.ledger = NotificationOwnership("session")
        self.ledger.bind_bus(self.binding)
        self.ledger.observe(self.ledger.begin_observation(self.binding),
                            OwnerEvidence(OwnerStatus.KNOWN, ":1.42"))
        self.request = NotificationRequest(
            TransactionId("session", 1), Operation.PUBLISH, "production", "official_alert",
            100, 1, 1, title="NOAA", body="Message", official_key="key",
        )
        self.pub = IndependentPublication(self.request, self.ledger, self.binding, ":1.42")

    def submit(self):
        return self.pub.submit(WireStamp(self.binding, 10))

    def reply(self, ident=92):
        sub = self.submit()
        self.assertTrue(self.pub.reply(sub, WireStamp(self.binding, 20), WireReply(ReplyKind.OK, ident)))

    def result(self, status=Status.COMPLETED, exposure=Exposure.REPLY_RECEIVED, ident=92):
        return TransactionResult(
            self.request.identity, Operation.PUBLISH, status, exposure, 100, 100, 101,
            ":1.42", ":1.42", 0, ident, None, None,
            terminal_stage=Stage.OWNER_AFTER, reply_kind=ReplyKind.OK,
        )

    def event(self, ident=92, seq=15, reason=2):
        snap = self.ledger.snapshot
        return CloseEvidence(self.binding, seq, ":1.42", ident, reason,
                             snap.epoch, snap.authority_generation, True, True)

    def test_exact_origin_shape(self):
        self.assertEqual("official", independent_origin(self.request))
        manual = replace(self.request, origin="manual", kind="test", official_key="")
        self.assertEqual("manual", independent_origin(manual))
        for req in (
            replace(self.request, official_key=""), replace(self.request, episode=1),
            replace(self.request, kp_class=5), replace(self.request, kind="kp_notification"),
            replace(self.request, expected_owner=":1.42"), replace(manual, official_key="key"),
            replace(manual, kind="official_alert"), replace(self.request, notification_id=92,
                expected_owner=":1.42", owner_epoch=1, slot_generation=1),
        ):
            self.assertIsNone(independent_origin(req))

    def test_independent_outcome_is_immutable_and_has_no_ack_field(self):
        self.reply()
        out = self.pub.finish(self.result(), self.ledger, True)
        self.assertEqual(IndependentKind.PUBLISHED, out.kind)
        with self.assertRaises(FrozenInstanceError):
            out.notification_id = 93
        self.assertFalse(hasattr(out, "dismissal_candidate"))
        self.assertIsNone(self.ledger.active)
        self.assertIsNone(self.ledger.reservation)

    def test_early_close_retains_history_without_kp_authority(self):
        sub = self.submit()
        self.pub.closure(self.event())
        self.pub.reply(sub, WireStamp(self.binding, 20), WireReply(ReplyKind.OK, 92))
        out = self.pub.finish(self.result(), self.ledger, True)
        self.assertEqual(IndependentKind.CLOSED, out.kind)
        entry = self.ledger.independent_entry(self.binding.guid, ":1.42", 92)
        self.assertEqual(IndependentStatus.RETIRED, entry.status)
        self.assertEqual(1, self.ledger.ledger_count)
        self.assertIsNone(self.pub.finish(self.result(), self.ledger, True))

    def test_unknown_close_reason_retained_uncertain(self):
        sub = self.submit()
        self.pub.closure(self.event(reason=4))
        self.pub.reply(sub, WireStamp(self.binding, 20), WireReply(ReplyKind.OK, 92))
        out = self.pub.finish(self.result(), self.ledger, True)
        self.assertEqual(IndependentKind.UNCERTAIN, out.kind)

    def test_bounded_early_evidence(self):
        sub = self.submit()
        for ident in range(1, 34):
            self.pub.closure(self.event(ident, seq=11+ident))
        self.assertTrue(self.pub.overflow)
        self.assertEqual(32, len(self.pub.early))
        self.pub.reply(sub, WireStamp(self.binding, 50), WireReply(ReplyKind.OK, 92))
        self.assertEqual(IndependentKind.UNCERTAIN, self.pub.finish(
            self.result(), self.ledger, True).kind)

    def test_unbound_and_duplicate_callbacks_rejected(self):
        sub = self.submit()
        self.assertFalse(self.pub.reply(sub, WireStamp(replace(self.binding, generation=2), 20),
                                        WireReply(ReplyKind.OK, 92)))
        self.assertFalse(self.pub.reply(replace(sub), WireStamp(self.binding, 20),
                                        WireReply(ReplyKind.OK, 92)))
        self.assertTrue(self.pub.reply(sub, WireStamp(self.binding, 20), WireReply(ReplyKind.OK, 92)))
        self.assertFalse(self.pub.reply(sub, WireStamp(self.binding, 21), WireReply(ReplyKind.OK, 93)))

    def test_unknown_sent_id_does_not_invent_history(self):
        self.submit()
        out = self.pub.finish(self.result(Status.UNCERTAIN, Exposure.POSSIBLY_SENT, None),
                              self.ledger, True)
        self.assertEqual(IndependentKind.UNCERTAIN, out.kind)
        self.assertIsNone(out.notification_id)
        self.assertEqual(0, self.ledger.ledger_count)

    def test_known_uncertain_retained_without_mutating_kp(self):
        slot = self.ledger.adopt_new(self.ledger.reserve_new(1), 91)
        self.reply()
        out = self.pub.finish(self.result(Status.UNCERTAIN), self.ledger, True)
        self.assertEqual(IndependentKind.UNCERTAIN, out.kind)
        self.assertEqual(92, out.notification_id)
        self.assertEqual(slot, self.ledger.active)
        self.assertEqual(IndependentStatus.UNCERTAIN, self.ledger.independent_entry(
            self.binding.guid, ":1.42", 92).status)

    def test_collision_not_recorded_as_success(self):
        slot = self.ledger.adopt_new(self.ledger.reserve_new(1), 92)
        self.reply()
        out = self.pub.finish(self.result(), self.ledger, True)
        self.assertEqual(IndependentKind.COLLISION, out.kind)
        self.assertEqual(slot, self.ledger.active)
        self.assertIsNone(self.ledger.independent_entry(self.binding.guid, ":1.42", 92))


if __name__ == "__main__":
    unittest.main()
