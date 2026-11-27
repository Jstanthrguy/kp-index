"""KPA-06 request-local subprocess executor for the existing audio commands.

Called only by the accepted dispatcher worker. A successful normal command
return is backend-level completion (spd-say --wait includes discarded
messages), not acoustic evidence. After abnormal execution no process exit
or signal proves that daemon-owned playback has retired.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from time import monotonic, sleep

from .output_dispatcher import AudioRequest, Channel, Outcome, Status, DIAGNOSTIC_LIMIT

POLL_SECONDS = 0.01
TERM_SECONDS = 0.20
RETIRE_RESERVE = 0.50
STDERR_LIMIT = 1024
READ_SIZE = 65536


class AudioExecutor:
    """One direct child per request; never signal a service or process group.

    The worker owns launch, nonblocking diagnostics and reaping. Neither GTK
    nor the owner dispatcher waits on the child. Reserve deadline time for
    TERM/KILL; a stalled spawn or uninterruptible child cannot be guaranteed
    to retire, and the dispatcher independently enforces its deadline.
    """

    def __init__(self, *, which=shutil.which, popen=subprocess.Popen):
        self._which = which
        self._popen = popen

    @staticmethod
    def _detail(reason, captured):
        diagnostic = bytes(captured).decode("utf-8", errors="replace")
        diagnostic = " ".join(diagnostic.split())
        return (reason + (": " + diagnostic if diagnostic else ""))[:DIAGNOSTIC_LIMIT]

    @staticmethod
    def _read_stderr(child, captured):
        # Drain a bounded chunk per turn even once the retained buffer is
        # full, so an active child cannot block on a full stderr pipe.
        try:
            data = os.read(child.stderr.fileno(), READ_SIZE)
        except (BlockingIOError, InterruptedError):
            return
        remaining = STDERR_LIMIT - len(captured)
        if remaining > 0:
            captured.extend(data[:remaining])

    def _retire(self, child, deadline):
        """Best-effort bounded retirement of the exact direct child only."""
        try:
            if child.poll() is not None:
                return True
            try:
                child.terminate()
            except OSError:
                pass
            term_deadline = min(monotonic() + TERM_SECONDS, deadline)
            while monotonic() < term_deadline:
                if child.poll() is not None:
                    return True
                sleep(min(POLL_SECONDS, max(0, term_deadline - monotonic())))
            if child.poll() is None:
                try:
                    child.kill()
                except OSError:
                    pass
            while monotonic() < deadline:
                if child.poll() is not None:
                    return True
                sleep(min(POLL_SECONDS, max(0, deadline - monotonic())))
            return child.poll() is not None
        except Exception:
            return False

    def __call__(self, request, cancel, deadline):
        if type(request) is not AudioRequest:
            raise ValueError("qualified audio request required")
        if cancel.is_set():
            return Outcome(Status.CANCELLED, True, "cancelled before launch")
        if monotonic() >= deadline:
            return Outcome(Status.FAILED, True, "execution deadline before launch")

        step = request.step
        name = "spd-say" if step.channel is Channel.SPEECH else "canberra-gtk-play"
        executable = self._which(name)
        if not executable:
            return Outcome(Status.FAILED, True, f"{name} is not installed")
        if step.channel is Channel.SPEECH:
            args = [executable, "--wait", "--rate", str(step.rate), "--", step.text]
        else:
            args = [executable, "--id=dialog-warning", "--description=Space weather alert"]

        # Preserve a useful cleanup budget; do not start near an expired job.
        if cancel.is_set():
            return Outcome(Status.CANCELLED, True, "cancelled before launch")
        if monotonic() >= deadline - RETIRE_RESERVE:
            return Outcome(Status.FAILED, True, "insufficient execution deadline before launch")
        try:
            child = self._popen(args, shell=False, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                close_fds=True)
        except (OSError, ValueError) as exc:
            # Popen's ordinary launch errors (exec failure, invalid argv)
            # occur before the requested executable can run.
            return Outcome(Status.FAILED, True,
                           self._detail(f"{name} launch failed: {exc}", b""))

        captured = bytearray()
        reason = ""
        try:
            os.set_blocking(child.stderr.fileno(), False)
            while True:
                # Cancellation/deadline wins over an unobserved completion.
                # This is conservative if the child exits concurrently.
                if cancel.is_set():
                    reason = f"{name} cancelled after launch"
                    break
                if monotonic() >= deadline - RETIRE_RESERVE:
                    reason = f"{name} execution deadline"
                    break
                self._read_stderr(child, captured)
                rc = child.poll()
                if rc is not None:
                    self._read_stderr(child, captured)
                    if rc == 0:
                        return Outcome(Status.COMPLETED, True,
                                       f"{name} returned normally; acoustic outcome unverified")
                    return Outcome(Status.UNCERTAIN, False,
                                   self._detail(f"{name} exited {rc}; playback retirement unverified",
                                                captured))
                cancel.wait(min(POLL_SECONDS,
                                max(0, deadline - RETIRE_RESERVE - monotonic())))
        except Exception as exc:
            reason = f"{name} execution error: {type(exc).__name__}"
        finally:
            # Normal/nonzero exits were reaped by poll(). Abnormal paths
            # continue through the explicit retirement block below.
            if not reason:
                child.stderr.close()

        # Cancellation may precede the execution deadline by many seconds.
        # Cap cleanup separately so a shutdown never waits out a speech job.
        cleanup_deadline = min(deadline, monotonic() + RETIRE_RESERVE)
        reaped = self._retire(child, cleanup_deadline)
        child.stderr.close()
        evidence = "child reaped" if reaped else "child reaping unconfirmed"
        return Outcome(Status.UNCERTAIN, False, self._detail(
            f"{reason}; {evidence}; playback retirement unverified", captured))
