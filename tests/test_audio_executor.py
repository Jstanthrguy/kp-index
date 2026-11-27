"""KPA-06 qualification using real, silent, request-owned child processes."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

from space_weather_monitor.audio_executor import AudioExecutor
from space_weather_monitor.output_dispatcher import (
    AudioDispatcher, AudioEvent, AudioStep, Channel, Status,
)


def event(channel=Channel.SPEECH, sequence=1, *, admitted=None):
    step = (AudioStep(channel, "-literal ; $(not-a-command)\nhello", 17)
            if channel is Channel.SPEECH else AudioStep(channel))
    return AudioEvent("test", sequence, "manual", "test", "title", "body",
                      "normal", 2, 3, time.monotonic() if admitted is None else admitted,
                      (step,))


class AudioExecutorTests(unittest.TestCase):
    def setUp(self):
        self.children = []
        self.calls = []
        self.cancel = threading.Event()
        self.launched = threading.Event()
        self.which = Mock(side_effect=lambda name: "/usr/bin/" + name)

    def tearDown(self):
        for proc in self.children:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
            if proc.stderr is not None:
                proc.stderr.close()

    def backend(self, source):
        def launch(args, **kwargs):
            self.calls.append((args, kwargs))
            child = subprocess.Popen([sys.executable, "-B", "-c", source], **kwargs)
            self.children.append(child)
            self.launched.set()
            return child
        return AudioExecutor(which=self.which, popen=launch)

    def execute(self, executor, channel=Channel.SPEECH, seconds=2):
        return executor(event(channel).request(0), self.cancel, time.monotonic() + seconds)

    def test_frozen_speech_argv_and_normal_reap(self):
        result = self.execute(self.backend("pass"))
        self.assertEqual(result.status, Status.COMPLETED)
        self.assertTrue(result.retired)
        args, kwargs = self.calls[0]
        self.assertEqual(args, ["/usr/bin/spd-say", "--wait", "--rate", "17",
                                "--", "-literal ; $(not-a-command)\nhello"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.PIPE)
        self.assertTrue(kwargs["close_fds"])
        self.assertEqual(self.children[0].returncode, 0)
        self.assertTrue(self.children[0].stderr.closed)

    def test_warning_tone_preserved(self):
        result = self.execute(self.backend("pass"), Channel.TONE)
        self.assertEqual(result.status, Status.COMPLETED)
        self.assertEqual(self.calls[0][0], ["/usr/bin/canberra-gtk-play",
                         "--id=dialog-warning", "--description=Space weather alert"])

    def test_missing_executable_is_prelaunch_failure(self):
        self.which.side_effect = None
        self.which.return_value = None
        result = self.execute(self.backend("pass"))
        self.assertEqual(result.status, Status.FAILED)
        self.assertTrue(result.retired)
        self.assertEqual(self.children, [])

    def test_exec_oserror_is_prelaunch_failure(self):
        executor = AudioExecutor(which=self.which,
                                 popen=Mock(side_effect=FileNotFoundError("gone")))
        result = self.execute(executor)
        self.assertEqual(result.status, Status.FAILED)
        self.assertTrue(result.retired)

    def test_cancel_before_launch(self):
        self.cancel.set()
        result = self.execute(self.backend("pass"))
        self.assertEqual(result.status, Status.CANCELLED)
        self.assertTrue(result.retired)
        self.assertEqual(self.children, [])

    def test_expired_before_launch(self):
        result = self.execute(self.backend("pass"), seconds=-1)
        self.assertEqual(result.status, Status.FAILED)
        self.assertTrue(result.retired)
        self.assertEqual(self.children, [])

    def test_nonzero_after_launch_is_not_retirement_proof(self):
        result = self.execute(self.backend("import sys; print('backend error', file=sys.stderr); sys.exit(7)"))
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertIn("7", result.diagnostic)
        self.assertIn("backend error", result.diagnostic)
        self.assertEqual(self.children[0].returncode, 7)

    def test_bounded_flood_diagnostics(self):
        result = self.execute(self.backend("import os; os.write(2, b'x' * 2000000); raise SystemExit(3)"))
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertLessEqual(len(result.diagnostic), 256)
        self.assertEqual(self.children[0].returncode, 3)

    def test_deadline_reaps_but_does_not_claim_playback_retired(self):
        start = time.monotonic()
        result = self.execute(self.backend("import time; time.sleep(30)"), seconds=.8)
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertIn("deadline", result.diagnostic)
        self.assertIsNotNone(self.children[0].returncode)
        self.assertLess(time.monotonic() - start, 1.2)

    def test_cancel_after_spawn_is_uncertain(self):
        executor = self.backend("import time; time.sleep(30)")
        def cancel():
            self.launched.wait(1)
            self.cancel.set()
        thread = threading.Thread(target=cancel)
        thread.start()
        try:
            result = self.execute(executor)
        finally:
            thread.join(timeout=2)
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertIn("cancel", result.diagnostic)
        self.assertIsNotNone(self.children[0].returncode)

    def test_term_ignoring_child_is_killed_and_reaped(self):
        executor = self.backend("import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)")
        result = self.execute(executor, seconds=1.2)
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertEqual(self.children[0].returncode, -9)
        self.assertFalse(result.retired)

    def test_nonblocking_setup_failure_still_reaps_child(self):
        executor = self.backend("import time; time.sleep(30)")
        with patch("space_weather_monitor.audio_executor.os.set_blocking",
                   side_effect=OSError("setup failed")):
            result = self.execute(executor)
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertIn("execution error", result.diagnostic)
        self.assertIsNotNone(self.children[0].returncode)
        self.assertTrue(self.children[0].stderr.closed)

    def test_near_deadline_prevents_new_child(self):
        result = self.execute(self.backend("pass"), seconds=.2)
        self.assertEqual(result.status, Status.FAILED)
        self.assertTrue(result.retired)
        self.assertEqual(self.children, [])

    def test_tone_nonzero_is_conservative(self):
        result = self.execute(self.backend("raise SystemExit(4)"), Channel.TONE)
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertIn("canberra-gtk-play exited 4", result.diagnostic)

    def test_cancel_during_resolution_prevents_launch(self):
        def lookup(name):
            self.cancel.set()
            return "/usr/bin/" + name
        self.which.side_effect = lookup
        result = self.execute(self.backend("pass"))
        self.assertEqual(result.status, Status.CANCELLED)
        self.assertTrue(result.retired)
        self.assertEqual(self.children, [])

    def test_unconfirmed_child_reaping_does_not_claim_success(self):
        child = Mock()
        child.poll.return_value = None
        child.stderr.fileno.return_value = 99
        def launch(*args, **kwargs):
            self.cancel.set()
            return child
        executor = AudioExecutor(which=self.which, popen=launch)
        with patch("space_weather_monitor.audio_executor.os.set_blocking"):
            result = self.execute(executor)
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        child.stderr.close.assert_called_once_with()
        self.assertEqual(result.status, Status.UNCERTAIN)
        self.assertFalse(result.retired)
        self.assertIn("child reaping unconfirmed", result.diagnostic)

    def test_dispatcher_successive_normal_requests_keep_lane_available(self):
        executor = self.backend("pass")
        dispatcher = AudioDispatcher("test", executor)
        self.addCleanup(dispatcher.begin_shutdown)
        self.assertTrue(dispatcher.submit(event(sequence=1)).accepted)
        self.assertTrue(dispatcher.submit(event(Channel.TONE, sequence=2)).accepted)
        results = []
        deadline = time.monotonic() + 2
        while len(results) < 2 and time.monotonic() < deadline:
            results.extend(dispatcher.advance(lambda _: None))
            time.sleep(.005)
        self.assertEqual([r.status for r in results], [Status.COMPLETED, Status.COMPLETED])
        self.assertEqual([r.identity.sequence for r in results], [1, 2])
        self.assertFalse(dispatcher.quarantined)
        self.assertEqual(len(self.children), 2)
        self.assertTrue(all(c.returncode == 0 for c in self.children))

    def test_dispatcher_quarantines_after_ambiguous_backend_failure(self):
        executor = self.backend("raise SystemExit(7)")
        dispatcher = AudioDispatcher("test", executor)
        self.addCleanup(dispatcher.begin_shutdown)
        self.assertTrue(dispatcher.submit(event(sequence=1)).accepted)
        self.assertTrue(dispatcher.submit(event(sequence=2)).accepted)
        results = []
        deadline = time.monotonic() + 2
        while not dispatcher.quarantined and time.monotonic() < deadline:
            results.extend(dispatcher.advance(lambda _: None))
            time.sleep(.005)
        self.assertTrue(dispatcher.quarantined)
        self.assertEqual([r.status for r in results], [Status.UNCERTAIN, Status.CANCELLED])
        self.assertEqual(len(self.children), 1)


if __name__ == "__main__":
    unittest.main()
