"""Deterministic isolated tests for the KPA-03 dispatcher.

Events synchronize fake execution. Wall-clock waits are watchdogs only;
policy and execution deadlines use a manually advanced monotonic clock.
"""
from dataclasses import FrozenInstanceError, replace
from threading import Event, Lock, Thread, get_ident
from time import monotonic, sleep
import unittest

from space_weather_monitor.output_dispatcher import (
    AudioDispatcher, AudioEvent, AudioStep, Channel, Outcome,
    RequestId, Result, Status, WAIT_CAPACITY, WAIT_SECONDS, SHUTDOWN_SECONDS,
)


class Clock:
    def __init__(self):
        self._lock = Lock()
        self._now = 100.0

    def __call__(self):
        with self._lock:
            return self._now

    def advance(self, seconds):
        with self._lock:
            self._now += seconds


def event(seq, clock, *, steps=None, origin="production", session="session"):
    return AudioEvent(
        session, seq, origin, "kp_combined", "Kp alert", "Body", "critical",
        1, 1, clock(), (AudioStep(Channel.SPEECH, "Hello", -20),)
        if steps is None else steps, kp_episode=1, kp_class=6,
    )


def allow(_request):
    return None


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.release = Event()
        self.started = Event()
        self.calls = []
        self.dispatchers = []

    def dispatcher(self, executor=None):
        if executor is None:
            executor = self.execute
        d = AudioDispatcher("session", executor, clock=self.clock)
        self.dispatchers.append(d)
        return d

    def execute(self, request, cancel, deadline):
        self.calls.append((request.identity, get_ident(), deadline))
        self.started.set()
        if not self.release.wait(2):
            return Outcome(Status.UNCERTAIN, False, "test watchdog")
        if cancel.is_set():
            return Outcome(Status.CANCELLED, True)
        return Outcome(Status.COMPLETED, True)

    def wait_for(self, predicate, message="watchdog expired"):
        deadline = monotonic() + 2.0
        while not predicate():
            if monotonic() >= deadline:
                self.fail(message)
            sleep(0.001)

    def collect(self, d, count, authorize=allow):
        results = []
        def enough():
            results.extend(d.advance(authorize))
            return len(results) >= count
        self.wait_for(enough)
        self.assertEqual(count, len(results))
        return results

    def tearDown(self):
        self.release.set()
        for d in self.dispatchers:
            d.begin_shutdown()
            self.wait_for(lambda: not d.worker_alive)
            d.advance(allow)

    def test_immutable_payload_and_identity(self):
        e = event(1, self.clock)
        r = e.request(0)
        with self.assertRaises(FrozenInstanceError):
            e.title = "changed"
        with self.assertRaises(FrozenInstanceError):
            r.step.rate = 20
        with self.assertRaises(ValueError):
            replace(e, steps=[r.step])
        with self.assertRaises(ValueError):
            replace(r.step, text={"mutable": True})
        with self.assertRaises(ValueError):
            replace(r, identity=RequestId("wrong", 1, Channel.SPEECH, 0))
        result = Result(r.identity, Status.COMPLETED, 100, 100, 101, True)
        with self.assertRaises(FrozenInstanceError):
            result.status = Status.FAILED
        with self.assertRaises(ValueError):
            replace(result, retired=False)

    def test_speech_then_tone_and_fifo_single_worker(self):
        d = self.dispatcher()
        steps = (AudioStep(Channel.SPEECH, "first"), AudioStep(Channel.TONE))
        self.assertTrue(d.submit(event(1, self.clock, steps=steps)).accepted)
        self.assertTrue(d.submit(event(2, self.clock)).accepted)
        owner = get_ident()
        authorizations = []
        def authorize(r):
            authorizations.append((r.identity, get_ident()))
            return None
        self.assertEqual((), d.advance(authorize))
        self.assertTrue(self.started.wait(1))
        self.assertEqual(1, len(self.calls))
        for _ in range(5):
            self.assertEqual((), d.advance(authorize))
        self.assertEqual(1, len(self.calls))
        self.release.set()
        results = self.collect(d, 3, authorize)
        self.assertEqual([(1, Channel.SPEECH), (1, Channel.TONE), (2, Channel.SPEECH)],
                         [(r.identity.sequence, r.identity.channel) for r in results])
        self.assertTrue(all(r.status is Status.COMPLETED for r in results))
        self.assertEqual(1, len({x[1] for x in self.calls}))
        self.assertNotEqual(owner, self.calls[0][1])
        self.assertTrue(all(tid == owner for _, tid in authorizations))

    def test_capacity_nonblocking_and_manual_has_no_bypass(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        for seq in range(2, WAIT_CAPACITY + 2):
            self.assertTrue(d.submit(event(seq, self.clock)).accepted)
        rejected = d.submit(event(WAIT_CAPACITY + 2, self.clock, origin="manual"))
        self.assertFalse(rejected.accepted)
        self.assertEqual(Status.SATURATED, rejected.results[0].status)
        self.assertEqual(WAIT_CAPACITY, d.waiting_count)
        self.assertEqual(WAIT_CAPACITY, d.high_water)
        self.assertEqual(1, len(self.calls))
        with self.assertRaises(ValueError):
            d.submit(event(WAIT_CAPACITY + 2, self.clock))

    def test_expired_at_admission_and_after_wait(self):
        d = self.dispatcher()
        stale = event(1, self.clock)
        self.clock.advance(WAIT_SECONDS)
        self.assertEqual(Status.EXPIRED, d.submit(stale).results[0].status)
        d.submit(event(2, self.clock))
        self.clock.advance(WAIT_SECONDS)
        result, = d.advance(allow)
        self.assertEqual(Status.EXPIRED, result.status)
        self.assertFalse(d.worker_alive)

    def test_expiry_after_authorization(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        def authorize(_):
            self.clock.advance(WAIT_SECONDS)
        result, = d.advance(authorize)
        self.assertEqual(Status.EXPIRED, result.status)
        self.assertFalse(d.worker_alive)

    def test_mute_revalidation_and_original_suppression(self):
        d = self.dispatcher()
        steps = (AudioStep(Channel.SPEECH, "hello", suppression="quiet"),
                 AudioStep(Channel.TONE))
        admission = d.submit(event(1, self.clock, steps=steps))
        self.assertTrue(admission.accepted)
        self.assertEqual(Status.SUPPRESSED, admission.results[0].status)
        seen = []
        def authorize(request):
            seen.append(request.identity.channel)
            return "muted"
        results = d.advance(authorize)
        self.assertEqual([Status.SUPPRESSED], [r.status for r in results])
        self.assertEqual([Channel.TONE], seen)
        self.assertFalse(d.worker_alive)

    def test_all_originally_suppressed_terminal_on_submit(self):
        d = self.dispatcher()
        a = d.submit(event(1, self.clock, steps=(
            AudioStep(Channel.SPEECH, "hi", suppression="muted"),)))
        self.assertFalse(a.accepted)
        self.assertEqual(Status.SUPPRESSED, a.results[0].status)
        self.assertEqual(0, d.waiting_count)

    def test_retire_pending_channel_keeps_other_step(self):
        d = self.dispatcher()
        steps = (AudioStep(Channel.SPEECH, "hi"), AudioStep(Channel.TONE))
        d.submit(event(1, self.clock, steps=steps))
        results = d.retire_pending(lambda r: r.step.channel is Channel.SPEECH, "disabled")
        self.assertEqual(1, len(results))
        self.assertEqual(Status.CANCELLED, results[0].status)
        self.assertEqual((), d.retire_pending(lambda r: r.step.channel is Channel.SPEECH, "again"))
        self.release.set()
        d.advance(allow)
        result, = self.collect(d, 1)
        self.assertEqual(Channel.TONE, result.identity.channel)
        self.assertEqual(1, len(self.calls))

    def test_retire_all_releases_capacity(self):
        d = self.dispatcher()
        for seq in range(1, WAIT_CAPACITY + 1):
            d.submit(event(seq, self.clock))
        self.assertEqual(WAIT_CAPACITY, len(d.retire_pending(lambda _: True, "mute")))
        self.assertEqual(0, d.waiting_count)
        self.assertTrue(d.submit(event(WAIT_CAPACITY + 1, self.clock)).accepted)
        self.assertEqual((), d.advance(lambda _: None))  # accepted work, not old work
        self.release.set()
        result, = self.collect(d, 1)
        self.assertEqual(WAIT_CAPACITY + 1, result.identity.sequence)

    def test_retire_pending_during_active_does_not_cancel_active(self):
        d = self.dispatcher()
        steps = (AudioStep(Channel.SPEECH, "hi"), AudioStep(Channel.TONE))
        d.submit(event(1, self.clock, steps=steps))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        result, = d.retire_pending(lambda _: True, "settings")
        self.assertEqual(Channel.TONE, result.identity.channel)
        self.release.set()
        result, = self.collect(d, 1)
        self.assertEqual(Status.COMPLETED, result.status)
        self.assertEqual(Channel.SPEECH, result.identity.channel)
        self.assertEqual((), d.advance(allow))
        self.assertEqual(1, len(self.calls))

    def test_wrong_session_and_nonmonotonic_id_rejected(self):
        d = self.dispatcher()
        with self.assertRaises(ValueError):
            d.submit(event(1, self.clock, session="foreign"))
        d.submit(event(5, self.clock))
        with self.assertRaises(ValueError):
            d.submit(event(4, self.clock))
        with self.assertRaises(ValueError):
            d.submit(event(5, self.clock))

    def test_duplicate_and_foreign_completion_do_not_retire_active(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        wrong = Result(RequestId("foreign", 1, Channel.SPEECH, 0),
                       Status.COMPLETED, 100, 100, 100, True)
        # White-box injection at the result-admission boundary, not the mailbox.
        self.assertEqual([], d._accept_result(wrong))
        self.assertIsNotNone(d.active_id)
        self.release.set()
        result, = self.collect(d, 1)
        self.assertEqual([], d._accept_result(result))
        self.assertIsNone(d.active_id)
        self.assertEqual((), d.advance(allow))

    def test_only_owner_controls_dispatcher(self):
        d = self.dispatcher()
        observed = []
        def other():
            for fn in (lambda: d.submit(event(1, self.clock)),
                       lambda: d.advance(allow), d.begin_shutdown,
                       lambda: d.retire_pending(lambda _: True, "x")):
                try:
                    fn()
                except RuntimeError:
                    observed.append("rejected")
        t = Thread(target=other)
        t.start()
        t.join(1)
        self.assertEqual(["rejected"] * 4, observed)

    def test_confirmed_failure_allows_following_work(self):
        calls = []
        def executor(request, _cancel, _deadline):
            calls.append(request.identity.sequence)
            return Outcome(Status.FAILED if len(calls) == 1 else Status.COMPLETED, True)
        d = self.dispatcher(executor)
        d.submit(event(1, self.clock))
        d.submit(event(2, self.clock))
        results = self.collect(d, 2)
        self.assertEqual([Status.FAILED, Status.COMPLETED], [r.status for r in results])
        self.assertEqual([1, 2], calls)
        self.assertFalse(d.quarantined)

    def test_uncertain_outcome_quarantines_and_retires_every_pending_step(self):
        d = self.dispatcher(lambda *_: Outcome(Status.FAILED, False))
        steps = (AudioStep(Channel.SPEECH, "hi"), AudioStep(Channel.TONE))
        d.submit(event(1, self.clock, steps=steps))
        d.submit(event(2, self.clock))
        results = self.collect(d, 3)
        self.assertEqual([Status.UNCERTAIN, Status.CANCELLED, Status.CANCELLED],
                         [r.status for r in results])
        self.assertTrue(d.quarantined)
        self.assertFalse(d.submit(event(3, self.clock)).accepted)
        self.assertEqual(0, d.waiting_count)

    def test_executor_exception_is_uncertain_not_false_retirement(self):
        def fail(*_):
            raise RuntimeError("untrusted details")
        d = self.dispatcher(fail)
        d.submit(event(1, self.clock))
        result, = self.collect(d, 1)
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertFalse(result.retired)
        self.assertEqual("executor raised RuntimeError", result.diagnostic)
        self.assertTrue(d.quarantined)

    def test_invalid_executor_outcome_is_uncertain(self):
        d = self.dispatcher(lambda *_: None)
        d.submit(event(1, self.clock))
        result, = self.collect(d, 1)
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertTrue(d.quarantined)

    def test_authorizer_exception_is_pre_execution_failure(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        def fail(_):
            raise ValueError("bad policy")
        result, = d.advance(fail)
        self.assertEqual(Status.FAILED, result.status)
        self.assertTrue(result.retired)
        self.assertFalse(d.quarantined)
        self.assertFalse(d.worker_alive)

    def test_execution_deadline_quarantines_noncooperative_worker(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        d.submit(event(2, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        self.clock.advance(45)
        results = d.advance(allow)
        self.assertEqual([Status.UNCERTAIN, Status.CANCELLED], [r.status for r in results])
        self.assertTrue(d.quarantined)
        self.release.set()
        self.wait_for(lambda: not d.worker_alive)
        self.assertEqual((), d.advance(allow))
        self.assertEqual(1, len(self.calls))

    def test_shutdown_pending_and_active_cooperative(self):
        d = self.dispatcher()
        steps = (AudioStep(Channel.SPEECH, "hi"), AudioStep(Channel.TONE))
        d.submit(event(1, self.clock, steps=steps))
        d.submit(event(2, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        results = d.begin_shutdown()
        self.assertEqual([Status.CANCELLED, Status.CANCELLED], [r.status for r in results])
        self.assertEqual((), d.begin_shutdown())
        self.assertFalse(d.shutdown_complete)
        self.assertFalse(d.submit(event(3, self.clock)).accepted)
        self.release.set()
        result, = self.collect(d, 1)
        self.assertEqual(Status.CANCELLED, result.status)
        self.wait_for(lambda: d.shutdown_complete)
        self.assertFalse(d.quarantined)
        self.assertEqual(1, len(self.calls))

    def test_shutdown_deadline_is_honest_if_executor_stalls(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        d.begin_shutdown()
        self.clock.advance(SHUTDOWN_SECONDS)
        result, = d.advance(allow)
        self.assertEqual(Status.UNCERTAIN, result.status)
        self.assertTrue(d.shutdown_deadline_reached)
        self.assertTrue(d.shutdown_overrun)
        self.assertFalse(d.shutdown_complete)
        self.release.set()
        self.wait_for(lambda: not d.worker_alive)
        self.assertEqual((), d.advance(allow))
        self.assertFalse(d.shutdown_complete)

    def test_mixed_suppression_survives_saturation_and_shutdown(self):
        d = self.dispatcher()
        steps = (AudioStep(Channel.SPEECH, "hi", suppression="quiet"),
                 AudioStep(Channel.TONE))
        a = d.submit(event(1, self.clock, steps=steps))
        self.assertTrue(a.accepted)
        self.assertEqual(Status.SUPPRESSED, a.results[0].status)
        for seq in range(2, WAIT_CAPACITY + 1):
            d.submit(event(seq, self.clock))
        rejected = d.submit(event(WAIT_CAPACITY + 1, self.clock, steps=steps))
        self.assertEqual([Status.SUPPRESSED, Status.SATURATED],
                         [r.status for r in rejected.results])
        cancelled = d.begin_shutdown()
        self.assertEqual(WAIT_CAPACITY, len(cancelled))
        self.assertEqual(Channel.TONE, cancelled[0].identity.channel)
        self.assertFalse(d._retired_steps)

    def test_late_confirmed_execution_is_not_success(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        self.clock.advance(45)
        self.release.set()
        self.wait_for(lambda: not d._results.empty())
        result, = d.advance(allow)
        self.assertEqual(Status.FAILED, result.status)
        self.assertTrue(result.retired)
        self.assertFalse(d.quarantined)

    def test_late_confirmed_shutdown_reports_overrun(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        d.advance(allow)
        self.assertTrue(self.started.wait(1))
        d.begin_shutdown()
        self.clock.advance(SHUTDOWN_SECONDS)
        self.release.set()
        self.wait_for(lambda: not d.worker_alive)
        result, = d.advance(allow)
        self.assertEqual(Status.FAILED, result.status)
        self.assertTrue(result.retired)
        self.assertTrue(d.shutdown_complete)
        self.assertTrue(d.shutdown_overrun)

    def test_shutdown_before_worker_created(self):
        d = self.dispatcher()
        d.submit(event(1, self.clock))
        result, = d.begin_shutdown()
        self.assertEqual(Status.CANCELLED, result.status)
        self.assertTrue(d.shutdown_complete)
        self.assertFalse(d.worker_alive)

    def test_shutdown_immediately_after_handoff_never_strands_job(self):
        # Exercise the launch/stop boundary with an executor that cooperates.
        for _ in range(20):
            def executor(_r, cancel, _deadline):
                cancel.wait(1)
                return Outcome(Status.CANCELLED, True)
            d = self.dispatcher(executor)
            d.submit(event(1, self.clock))
            d.advance(allow)
            d.begin_shutdown()
            result, = self.collect(d, 1)
            self.assertEqual(Status.CANCELLED, result.status)
            self.wait_for(lambda: d.shutdown_complete)


if __name__ == "__main__":
    unittest.main()
