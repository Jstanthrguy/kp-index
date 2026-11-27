"""KPA-07A: exclusive startup admission before any runtime output authority.

The context is held for the whole application lifetime. The lock coordinates
cooperating instances, not legacy writers or hostile filesystem mutation.
Recovery is an explicit offline decision against the exact inspected bytes.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import fcntl
import hashlib
import math
import os
from pathlib import Path
import stat
from threading import get_ident
from uuid import uuid4

from .config import default_state
from .notification_persistence import (
    EXPOSURE_KEY, DurableStateStore, ExposureJournal, ExposureRecord,
    LoadStatus, Phase,
)
from .util import parse_noaa_datetime


class BootstrapError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class StateAdmission:
    status: LoadStatus
    sha256: str | None = None
    exposure: ExposureRecord | None = None
    uncertain_episode: int | None = None
    detail: str = ""


def _regular_owned(path, *, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise BootstrapError(f"unsafe state or lock file: {path}")
    return info


def _recognition_state(state, *, legacy):
    """Validate all fields consumed by recognition, not just exposure.

    Missing legacy defaults may be supplied; malformed existing values are
    never silently repaired. Preserve unrelated keys and valid evidence.
    """
    candidate = deepcopy(state)
    defaults = default_state()
    if legacy:
        for key, value in defaults.items():
            if key != "channels":
                candidate.setdefault(key, value)
        for name, channel in defaults["channels"].items():
            actual = candidate["channels"].setdefault(name, {})
            if type(actual) is not dict:
                raise ValueError(f"invalid {name} channel")
            for key, value in channel.items():
                actual.setdefault(key, value)
    if not defaults.keys() <= candidate.keys():
        raise ValueError("incomplete recognition state")
    if type(candidate["initialized"]) is not bool:
        raise ValueError("invalid initialized flag")
    for key in ("last_kp", "last_provisional_kp"):
        value = candidate[key]
        if value is not None and (
                type(value) not in (int, float) or not 0 <= value <= 9
                or not math.isfinite(value)):
            raise ValueError(f"invalid {key}")
    def timestamp(value):
        if value is not None:
            if type(value) is not str:
                raise ValueError("invalid timestamp type")
            parse_noaa_datetime(value)
    for key in ("last_kp_time", "last_provisional_kp_time", "muted_until"):
        timestamp(candidate[key])
    keys = candidate["seen_alert_keys"]
    if type(keys) is not list or any(type(key) is not str for key in keys):
        raise ValueError("invalid official message keys")
    for name, required in defaults["channels"].items():
        channel = candidate["channels"].get(name)
        if type(channel) is not dict or not required.keys() <= channel.keys():
            raise ValueError(f"incomplete {name} channel")
        if type(channel["active"]) is not bool:
            raise ValueError(f"invalid {name} activity")
        timestamp(channel["below_since"])
        timestamp(channel["last_emitted"])
    channel = candidate["channels"]["notification"]
    if legacy and channel["episode"] == 0 and channel["active"]:
        channel["episode"] = 1
    if channel["acknowledged"] and channel["highest_notified_class"] is None:
        raise ValueError("acknowledgment without delivery history")
    if channel["episode"] == 0 and (
            channel["active"] or channel["highest_notified_class"] is not None
            or channel["last_escalation_attempt_class"] is not None
            or channel["acknowledged"] or channel["delivery_uncertain_episode"] is not None):
        raise ValueError("result authority without episode")
    return candidate


class _LockedStore(DurableStateStore):
    """The journal cannot persist after its bootstrap lock is released."""
    def __init__(self, path, anchor, guard):
        super().__init__(path, anchor=anchor)
        self._guard = guard

    def load(self):
        self._guard()
        _regular_owned(self.path, missing=True)
        return super().load()

    def commit(self, state):
        self._guard()
        _regular_owned(self.path, missing=True)
        return super().commit(state)


class RuntimeBootstrap:
    def __init__(self, path, *, anchor):
        self.path = Path(path).absolute()
        self.anchor = Path(anchor).absolute()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._owner = get_ident()
        self._pid = os.getpid()
        self._fd = None
        self._entered = False
        self._issued = False
        self._failed = False
        self._store = None

    def __enter__(self):
        if self._entered or get_ident() != self._owner or os.getpid() != self._pid:
            raise BootstrapError("bootstrap is single-use and owner-bound")
        self._entered = True
        fd = None
        try:
            if (not self.anchor.is_dir() or self.anchor.resolve() != self.anchor
                    or not self.path.parent.is_relative_to(self.anchor)
                    or self.path.resolve() != self.path):
                raise BootstrapError("canonical state path and existing anchor required")
            parent = self.anchor
            for part in self.path.parent.relative_to(self.anchor).parts:
                parent = parent / part
                parent.mkdir(mode=0o700, exist_ok=True)
                if parent.is_symlink() or not parent.is_dir():
                    raise BootstrapError("unsafe state directory")
            info = self.path.parent.stat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise BootstrapError("state directory must be owner-controlled")
            _regular_owned(self.path, missing=True)
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                         | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
            held = os.fstat(fd)
            named = _regular_owned(self.lock_path)
            if (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
                raise BootstrapError("lock identity changed")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BootstrapError("state path is locked by another instance") from exc
            self._fd = fd
            self._guard()
            self._store = _LockedStore(self.path, self.anchor, self._guard)
            return self
        except (OSError, ValueError, RuntimeError) as exc:
            self._fd = None
            if fd is not None:
                os.close(fd)
            if isinstance(exc, BootstrapError):
                raise
            raise BootstrapError(str(exc)) from exc

    def __exit__(self, *_args):
        if get_ident() != self._owner or os.getpid() != self._pid:
            raise BootstrapError("bootstrap owner required")
        fd, self._fd = self._fd, None
        if fd is not None:
            # Do not unlink the lock: another process may already hold or
            # be opening this inode. The kernel releases on close or exit.
            os.close(fd)

    def _guard(self):
        if get_ident() != self._owner or os.getpid() != self._pid or self._fd is None:
            raise BootstrapError("exclusive state lock required")
        try:
            held = os.fstat(self._fd)
            named = _regular_owned(self.lock_path)
            if ((held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)
                    or self.path.resolve() != self.path):
                raise BootstrapError("state or lock identity changed")
        except OSError as exc:
            raise BootstrapError("state or lock identity unavailable") from exc

    def _before_issue(self):
        self._guard()
        if self._issued or self._failed:
            raise BootstrapError("startup authority already issued or failed")

    def _read(self):
        self._before_issue()
        info = _regular_owned(self.path, missing=True)
        try:
            digest = hashlib.sha256(self.path.read_bytes()).hexdigest() if info else None
            loaded = self._store.load()
            after = _regular_owned(self.path, missing=True)
            current = hashlib.sha256(self.path.read_bytes()).hexdigest() if after else None
        except OSError as exc:
            return StateAdmission(LoadStatus.IO_ERROR, detail=str(exc)), None
        if digest != current:
            raise BootstrapError("state bytes changed during inspection")
        if loaded.status not in (LoadStatus.VALID, LoadStatus.LEGACY):
            return StateAdmission(loaded.status, digest, detail=loaded.detail), None
        try:
            state = _recognition_state(loaded.state, legacy=loaded.status is LoadStatus.LEGACY)
            raw = state.get(EXPOSURE_KEY)
            exposure = ExposureRecord.from_json(raw) if raw is not None else None
        except (ValueError, TypeError, OverflowError, KeyError) as exc:
            return StateAdmission(LoadStatus.INVALID, digest, detail=str(exc)), None
        uncertainty = state["channels"]["notification"]["delivery_uncertain_episode"]
        return StateAdmission(loaded.status, digest, exposure, uncertainty), state

    def inspect(self):
        return self._read()[0]

    def _commit(self, state):
        try:
            result = self._store.commit(state)
            if not result.committed:
                raise BootstrapError(f"state commit {result.status.value}: {result.detail}")
        except Exception:
            self._failed = True
            raise

    def initialize_fresh(self, *, confirmed=False):
        admission, _ = self._read()
        if confirmed is not True or admission.status is not LoadStatus.MISSING:
            raise BootstrapError("explicit fresh initialization of missing state required")
        journal = ExposureJournal(self._store, uuid4().hex)
        try:
            result = journal.initialize_new(default_state())
            if not result.committed:
                raise BootstrapError(f"fresh state commit {result.status.value}: {result.detail}")
        except Exception:
            self._failed = True
            raise

    def migrate_legacy(self, expected_sha256, *, legacy_stopped=False):
        admission, state = self._read()
        if (legacy_stopped is not True or admission.status is not LoadStatus.LEGACY
                or expected_sha256 != admission.sha256):
            raise BootstrapError("explicit stopped-legacy migration of exact inspected state required")
        # A historical positive episode is not proof that its popup retired,
        # even if its recognition channel is inactive or acknowledged.
        episode = state["channels"]["notification"]["episode"]
        state[EXPOSURE_KEY] = (
            ExposureRecord(episode, Phase.UNRESOLVED).to_json() if episode else None)
        self._commit(state)

    def abandon(self, expected_sha256, *, confirmed=False):
        admission, state = self._read()
        if (confirmed is not True or admission.status is not LoadStatus.VALID
                or expected_sha256 != admission.sha256
                or (admission.exposure is None and admission.uncertain_episode is None)):
            raise BootstrapError("explicit abandonment of exact inspected unresolved state required")
        # Offline-only: no slot exists and no current-process work can be
        # cancelled here. Record the decision, not fictional retirement.
        state["kp_notification_abandonment"] = {
            "version": 1, "decision": "operator_abandonment",
            "source_sha256": admission.sha256,
            "exposure": deepcopy(state[EXPOSURE_KEY]),
            "uncertain_episode": admission.uncertain_episode,
        }
        state[EXPOSURE_KEY] = None
        state["channels"]["notification"]["delivery_uncertain_episode"] = None
        self._commit(state)

    def open_journal(self):
        admission, _ = self._read()
        if admission.status is not LoadStatus.VALID:
            raise BootstrapError(f"startup state not qualified: {admission.status.value}: {admission.detail}")
        try:
            journal = ExposureJournal(self._store, uuid4().hex)
            if journal.load_status is not LoadStatus.VALID:
                raise BootstrapError("state changed before journal admission")
            if journal.dirty:
                result = journal.retry()
                if not result.committed:
                    raise BootstrapError(f"restart fence commit {result.status.value}: {result.detail}")
            self._issued = True
            return journal
        except Exception:
            self._failed = True
            raise
