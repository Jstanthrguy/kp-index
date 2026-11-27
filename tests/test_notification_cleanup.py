"""Offline qualification of restricted cleanup authority."""
from dataclasses import FrozenInstanceError, replace
import unittest

from space_weather_monitor.notification_async_transport import (
    Exposure, NotificationRequest, Operation, ReplyKind, Stage, Status,
    TransactionId, TransactionResult, WireReply, WireStamp,
)
from space_weather_monitor.notification_cleanup import (
    CleanupAuthority, CleanupGroup, CleanupTarget,
)
from space_weather_monitor.notification_ownership import BusBinding
from space_weather_monitor.notification_signal_ingress import CloseEvidence


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.binding = BusBinding("session", 1, "a" * 32, ":1.100")
        self.origin = TransactionId("session", 1)
        self.original = NotificationRequest(
            self.origin, Operation.PUBLISH, "production", "kp_notification",
            100.0, 1, 1, title="Kp", episode=1, kp_class=6,
        )
        self.authority = CleanupAuthority(
            self.origin, self.binding, ":1.42", 1, 2, 1, 100.0, 120.0,
            (CleanupTarget(92, 1, True, 10), CleanupTarget(101, 1, False, 10)),
        )
        self.group = CleanupGroup(self.authority)

    def event(self, ident=92, sequence=11, reason=3, **changes):
        values = dict(binding=self.binding, sequence=sequence, sender=":1.42",
                      notification_id=ident, reason=reason, owner_epoch=1,
                      authority_generation=2, current_owner=True, subscriptions_ready=True)
        values.update(changes)
        return CloseEvidence(**values)

    def prepare(self, seq=2, now=101):
        return self.group.prepare(TransactionId("session", seq), self.original, now)

    def result(self, request, status=Status.COMPLETED, exposure=Exposure.REPLY_RECEIVED):
        return TransactionResult(
            request.identity, Operation.CLOSE, status, exposure, request.admitted_at,
            request.admitted_at, request.admitted_at + 1, ":1.42", ":1.42",
            request.notification_id, None, request.owner_epoch, request.slot_generation,
            terminal_stage=Stage.OWNER_AFTER, reply_kind=ReplyKind.OK,
        )

    def test_authority_immutable_and_two_distinct_targets_maximum(self):
        with self.assertRaises(FrozenInstanceError):
            self.authority.deadline = 121
        with self.assertRaises(FrozenInstanceError):
            self.authority.targets[0].notification_id = 93
        for change in (
            dict(deadline=121), dict(targets=()), dict(owner=":bad"),
            dict(targets=(self.authority.targets[0],) * 2),
            dict(targets=self.authority.targets + (CleanupTarget(102, 1, False, 10),)),
            dict(binding=replace(self.binding, session="foreign")),
        ):
            with self.assertRaises(ValueError):
                replace(self.authority, **change)

    def test_no_close_authority_from_foreign_or_unready_signal(self):
        for event in (
            self.event(sender=":1.50"), self.event(owner_epoch=2),
            self.event(binding=replace(self.binding, generation=2)),
            self.event(current_owner=False), self.event(subscriptions_ready=False),
            self.event(ident=999),
        ):
            self.assertFalse(self.group.observe(event, 101))
        self.assertEqual((), self.group.retired_ids)
        self.assertFalse(self.group.complete(101))

    def test_pre_reply_closure_blocks_addressing_ambiguous_identity(self):
        self.assertFalse(self.group.observe(self.event(sequence=10), 101))
        request = self.prepare()
        self.assertEqual(101, request.notification_id)
        self.assertFalse(self.group.observe(self.event(sequence=12), 101))

    def test_two_targets_require_two_distinct_confirmations(self):
        self.assertTrue(self.group.observe(self.event(), 101))
        self.assertFalse(self.group.observe(self.event(sequence=12), 101))
        self.assertFalse(self.group.complete(101))
        self.assertTrue(self.group.observe(self.event(101, sequence=13), 101))
        self.assertTrue(self.group.complete(101))
        self.assertIsNone(self.prepare())

    def test_conflicting_reasons_revoke_retirement_evidence(self):
        self.group.observe(self.event(), 101)
        self.assertFalse(self.group.observe(self.event(sequence=12, reason=2), 101))
        self.assertEqual((), self.group.retired_ids)
        self.assertEqual(101, self.prepare().notification_id)

    def test_pending_cleanup_cannot_be_replaced_or_retried(self):
        request = self.prepare()
        self.assertIsNone(self.prepare(seq=3))
        self.assertTrue(self.group.authorizes(request, ":1.42", 102))
        self.assertFalse(self.group.authorizes(replace(request, notification_id=101), ":1.42", 102))
        self.assertFalse(self.group.authorizes(request, ":1.50", 102))
        submitted = self.group.submitted(request, WireStamp(self.binding, 20), 102)
        self.assertFalse(self.group.authorizes(request, ":1.42", 102))
        self.assertTrue(self.group.reply(submitted, WireStamp(self.binding, 21), WireReply(ReplyKind.OK)))
        self.assertTrue(self.group.terminal(self.result(request)))
        self.assertFalse(self.group.complete(103))
        second = self.prepare(seq=3, now=103)
        self.assertEqual(101, second.notification_id)
        self.assertEqual(request.cleanup_deadline, second.cleanup_deadline)
        self.assertEqual(self.origin, second.cleanup_origin)

    def test_method_reply_is_not_retirement_proof(self):
        request = self.prepare()
        submitted = self.group.submitted(request, WireStamp(self.binding, 20), 102)
        self.group.reply(submitted, WireStamp(self.binding, 21), WireReply(ReplyKind.OK))
        self.group.terminal(self.result(request))
        self.assertEqual((), self.group.retired_ids)

    def test_ambiguous_sent_close_never_releases_group(self):
        request = self.prepare()
        self.group.submitted(request, WireStamp(self.binding, 20), 102)
        self.group.observe(self.event(sequence=21), 103)
        self.group.observe(self.event(101, sequence=22), 103)
        self.group.terminal(self.result(request, Status.UNCERTAIN, Exposure.POSSIBLY_SENT))
        self.assertTrue(self.group.failed)
        self.assertFalse(self.group.complete(103))
        self.assertIsNone(self.prepare(seq=3))

    def test_passive_only_group_never_submits(self):
        group = CleanupGroup(self.authority, passive_only=True)
        self.assertIsNone(group.prepare(TransactionId("session", 2), self.original, 101))
        group.observe(self.event(), 101)
        group.observe(self.event(101, sequence=12), 101)
        self.assertTrue(group.complete(101))

    def test_deadline_never_resets_or_accepts_late_retirement(self):
        self.group.observe(self.event(), 119)
        self.assertFalse(self.group.observe(self.event(101), 120))
        self.assertFalse(self.group.complete(120))
        self.assertIsNone(self.prepare(now=120))

    def test_invalidation_revokes_all_authority(self):
        request = self.prepare()
        self.group.invalidate()
        self.assertFalse(self.group.authorizes(request, ":1.42", 102))
        self.assertFalse(self.group.observe(self.event(), 102))
        self.assertFalse(self.group.complete(102))


if __name__ == "__main__":
    unittest.main()
