"""Offline Kp exposure persistence; no transport or production integration.

The controller is the sole state writer in its owning context. The caller must
ensure exclusive process ownership of the explicit state path. A persisted
record is a restriction, never a restart-time notification identity.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
import math
import os
from pathlib import Path
import tempfile
from threading import get_ident

from .notification_async_transport import NotificationRequest, Operation

EXPOSURE_KEY = "kp_notification_exposure"


class Phase(str, Enum):
    PENDING = "publication_pending"
    LIVE = "live_exposure"
    UNRESOLVED = "unresolved_exposure"


@dataclass(frozen=True, slots=True)
class ExposureRecord:
    episode: int
    phase: Phase

    def __post_init__(self):
        if type(self.episode) is not int or self.episode <= 0:
            raise ValueError("invalid exposure episode")
        if type(self.phase) is not Phase:
            raise ValueError("invalid exposure phase")

    def to_json(self):
        return {"version": 1, "episode": self.episode, "phase": self.phase.value}

    @classmethod
    def from_json(cls, raw):
        if (type(raw) is not dict or set(raw) != {"version", "episode", "phase"}
                or type(raw["version"]) is not int or raw["version"] != 1):
            raise ValueError("invalid exposure record")
        return cls(raw["episode"], Phase(raw["phase"]))


class LoadStatus(str, Enum):
    VALID = "valid"
    MISSING = "missing"
    LEGACY = "legacy"
    INVALID = "invalid"
    IO_ERROR = "io_error"


class SaveStatus(str, Enum):
    COMMITTED = "committed"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class LoadResult:
    status: LoadStatus
    state: dict | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SaveResult:
    status: SaveStatus
    detail: str = ""

    @property
    def committed(self):
        return self.status is SaveStatus.COMMITTED


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("nonfinite JSON value")


def _validate_json(value):
    """Reject values that cannot round-trip as strict JSON."""
    if value is None or type(value) in (bool, int, str):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            _validate_json(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _validate_json(item)
        return
    raise ValueError("non-JSON state value")


def _validate(state, *, legacy=False):
    """Validate the Kp persistence boundary, retaining unrelated legacy keys."""
    _validate_json(state)
    if type(state) is not dict or type(state.get("channels")) is not dict:
        raise ValueError("invalid state root/channels")
    channel = state["channels"].get("notification")
    if type(channel) is not dict or type(channel.get("active")) is not bool:
        raise ValueError("invalid notification state")
    episode = channel.get("episode", 0 if legacy else None)
    if type(episode) is not int or episode < 0:
        raise ValueError("invalid recognition episode")
    for key in ("highest_notified_class", "last_escalation_attempt_class"):
        value = channel.get(key)
        if value is not None and (type(value) is not int or not 0 <= value <= 9):
            raise ValueError("invalid " + key)
    if type(channel.get("acknowledged", False)) is not bool:
        raise ValueError("invalid acknowledgment")
    uncertainty = channel.get("delivery_uncertain_episode")
    if uncertainty is not None and (type(uncertainty) is not int or not 0 <= uncertainty <= episode):
        raise ValueError("invalid episode uncertainty")
    if legacy:
        return None
    required = {"episode", "highest_notified_class", "last_escalation_attempt_class",
                "acknowledged", "delivery_uncertain_episode"}
    if not required.issubset(channel) or type(state.get("initialized")) is not bool:
        raise ValueError("incomplete qualified recognition state")
    if episode == 0 and (channel["active"] or channel["highest_notified_class"] is not None
                         or channel["last_escalation_attempt_class"] is not None
                         or channel["acknowledged"] or uncertainty is not None):
        raise ValueError("result authority without recognition episode")
    if channel["acknowledged"] and channel["highest_notified_class"] is None:
        raise ValueError("acknowledgment without delivery history")
    if EXPOSURE_KEY not in state:
        raise ValueError("exposure field absent")
    raw = state[EXPOSURE_KEY]
    exposure = None if raw is None else ExposureRecord.from_json(raw)
    if exposure is not None and exposure.episode > episode:
        raise ValueError("exposure episode exceeds recognition episode")
    return exposure


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DurableStateStore:
    """Explicit file path and existing directory anchor, no XDG lookup.

    Every directory link below the anchor is synchronized on every commit,
    including retries after partially successful directory creation.
    """

    def __init__(self, path, *, anchor=None):
        self.path = Path(path).absolute()
        self.anchor = Path(anchor).absolute() if anchor is not None else self.path.parent
        if not self.anchor.is_dir() or not self.path.parent.is_relative_to(self.anchor):
            raise ValueError("existing ancestor directory required")
        if self.anchor.resolve() != self.anchor or self.path.resolve() != self.path:
            raise ValueError("symlink or noncanonical path")
        self._owner = get_ident()

    def _check(self):
        if get_ident() != self._owner:
            raise RuntimeError("storage owner context required")

    def load(self):
        self._check()
        try:
            if self.path.resolve() != self.path:
                return LoadResult(LoadStatus.INVALID, detail="state path changed")
            with self.path.open(encoding="utf-8") as stream:
                state = json.load(stream, object_pairs_hook=_object,
                                  parse_constant=_invalid_constant)
        except FileNotFoundError:
            return LoadResult(LoadStatus.MISSING)
        except (OSError,) as exc:
            return LoadResult(LoadStatus.IO_ERROR, detail=str(exc))
        except (ValueError, UnicodeError, RuntimeError) as exc:
            return LoadResult(LoadStatus.INVALID, detail=str(exc))
        try:
            legacy = type(state) is dict and EXPOSURE_KEY not in state
            _validate(state, legacy=legacy)
        except (ValueError, TypeError, RecursionError) as exc:
            return LoadResult(LoadStatus.INVALID, detail=str(exc))
        return LoadResult(LoadStatus.LEGACY if legacy else LoadStatus.VALID, state)

    def commit(self, state):
        self._check()
        temporary = None
        replacing = False
        try:
            _validate(state)
            data = json.dumps(state, indent=2, sort_keys=True, allow_nan=False) + "\n"
            if self.path.resolve() != self.path:
                raise ValueError("state path changed")
            parent = self.anchor
            for part in self.path.parent.relative_to(self.anchor).parts:
                child = parent / part
                child.mkdir(exist_ok=True)
                if child.is_symlink() or not child.is_dir():
                    raise ValueError("invalid state directory")
                _sync_directory(parent)
                parent = child
            fd, temporary = tempfile.mkstemp(prefix="." + self.path.name + ".", dir=parent)
            try:
                stream = os.fdopen(fd, "w", encoding="utf-8")
            except Exception:
                os.close(fd)
                raise
            with stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            replacing = True
            os.replace(temporary, self.path)
            temporary = None
            _sync_directory(parent)
            return SaveResult(SaveStatus.COMMITTED)
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            return SaveResult(SaveStatus.UNCERTAIN if replacing else SaveStatus.FAILED,
                              str(exc))
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass  # only our exclusively created temporary is eligible


class PersistenceError(RuntimeError):
    pass


class PublicationDisposition(str, Enum):
    NOT_SENT = "not_sent"
    LIVE = "live"
    RETIRED = "retired"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True, eq=False)
class PublicationPermit:
    request: NotificationRequest


class ExposureJournal:
    """Main-context offline admission.

    C3C must qualify all dispositions/retirement against C2 evidence. This
    layer does not infer them from a wire reply, caller identity or owner name.
    """

    def __init__(self, store, session):
        if type(session) is not str or not session:
            raise ValueError("session required")
        self._owner = get_ident()
        self._store = store
        self._session = session
        loaded = store.load()
        self.load_status = loaded.status
        self.load_detail = loaded.detail
        self._state = deepcopy(loaded.state)
        self._revision = 0
        self._dirty = False
        self._pending = None
        self._taken = False
        self._previous = None
        self._previous_live = None
        self._live = None
        self._last = (0, -1)
        self.last_save = None
        if loaded.status is LoadStatus.VALID:
            exposure = _validate(self._state)
            if exposure is not None and exposure.phase is not Phase.UNRESOLVED:
                self._set_exposure(ExposureRecord(exposure.episode, Phase.UNRESOLVED))
                self._dirty = True

    def _check(self):
        if get_ident() != self._owner:
            raise RuntimeError("journal owner context required")

    @property
    def session(self):
        self._check()
        return self._session

    @property
    def previous_exposure(self):
        self._check()
        return self._previous

    @property
    def revision(self):
        self._check()
        return self._revision

    @property
    def state(self):
        self._check()
        return deepcopy(self._state)

    @property
    def dirty(self):
        self._check()
        return self._dirty

    @property
    def exposure(self):
        self._check()
        if self.load_status is not LoadStatus.VALID:
            raise PersistenceError("unqualified state")
        return _validate(self._state)

    def _set_exposure(self, record):
        self._state[EXPOSURE_KEY] = None if record is None else record.to_json()

    def _save(self):
        self._dirty = True
        self._revision += 1
        self.last_save = self._store.commit(self._state)
        self._dirty = not self.last_save.committed
        return self.last_save

    def initialize_new(self, state):
        """Explicit fresh-install decision; missing file alone is not proof."""
        self._check()
        if self.load_status is not LoadStatus.MISSING or self._store.load().status is not LoadStatus.MISSING:
            raise PersistenceError("fresh initialization not eligible")
        candidate = deepcopy(state)
        if type(candidate) is not dict or candidate.get(EXPOSURE_KEY) is not None:
            raise PersistenceError("fresh initialization cannot discard exposure")
        candidate[EXPOSURE_KEY] = None
        _validate(candidate)
        channel = candidate["channels"]["notification"]
        if (channel["episode"] != 0 or channel["active"]
                or channel.get("highest_notified_class") is not None
                or channel.get("last_escalation_attempt_class") is not None
                or channel.get("acknowledged", False)
                or channel.get("delivery_uncertain_episode") is not None
                or candidate.get("initialized") is not False):
            raise PersistenceError("not fresh recognition state")
        self._state = candidate
        self.load_status = LoadStatus.VALID
        return self._save()

    def persist_recognition(self, state, *, revision):
        """Accept a current recognition snapshot without surrendering exposure."""
        self._check()
        if (self.load_status is not LoadStatus.VALID or type(revision) is not int
                or revision != self._revision):
            raise PersistenceError("unqualified or stale recognition snapshot")
        candidate = deepcopy(state)
        if (type(candidate) is not dict or EXPOSURE_KEY not in candidate
                or candidate[EXPOSURE_KEY] != self._state[EXPOSURE_KEY]):
            raise PersistenceError("recognition cannot alter exposure")
        try:
            _validate(candidate)
        except (ValueError, TypeError, RecursionError) as exc:
            raise PersistenceError("invalid recognition state") from exc
        old = self._state["channels"]["notification"]
        new = candidate["channels"]["notification"]
        if not old["episode"] <= new["episode"] <= old["episode"] + 1:
            raise PersistenceError("episode advancement invalid")
        if new["episode"] != old["episode"] and (
                not new["active"] or new.get("highest_notified_class") is not None
                or new.get("last_escalation_attempt_class") is not None
                or new.get("acknowledged", False)
                or new.get("delivery_uncertain_episode") is not None):
            raise PersistenceError("new episode carries result authority")
        if new["episode"] == old["episode"]:
            for key in ("highest_notified_class", "acknowledged", "delivery_uncertain_episode"):
                if new.get(key) != old.get(key):
                    raise PersistenceError("recognition cannot alter result authority")
        self._state = candidate
        return self._save()

    def retry(self):
        """Save latest authoritative state only; never issue a permit or send."""
        self._check()
        if self.load_status is not LoadStatus.VALID or not self._dirty:
            raise PersistenceError("no eligible pending persistence")
        return self._save()

    def prepare(self, request):
        """Persist write-ahead exposure before returning one local permit."""
        self._check()
        if self.load_status is not LoadStatus.VALID or self._dirty or self._pending is not None:
            return None
        if (type(request) is not NotificationRequest or request.identity.session != self._session
                or request.operation is not Operation.PUBLISH or request.origin != "production"
                or request.kind not in ("kp_notification", "kp_combined") or request.official_key
                or request.kp_class is None or request.suppression):
            return None
        channel = self._state["channels"]["notification"]
        if (not channel["active"] or request.episode != channel["episode"]
                or not request.episode or channel.get("delivery_uncertain_episode") == request.episode):
            return None
        key = (request.identity.sequence, request.identity.ordinal)
        if key <= self._last:
            return None
        previous = self.exposure
        if previous is None:
            if request.notification_id:
                return None
        elif (previous.phase is not Phase.LIVE or self._live is None
              or not request.notification_id or previous.episode != request.episode):
            return None
        self._last = key
        self._set_exposure(ExposureRecord(request.episode, Phase.PENDING))
        if not self._save().committed:
            # No permit escaped: no new send is possible. Retry restores the
            # previous restriction, even if the pending write reached disk.
            self._set_exposure(previous)
            return None
        self._previous = previous
        self._previous_live = self._live
        self._pending = PublicationPermit(request)
        self._taken = False
        return self._pending

    def take(self, permit, request):
        """Non-I/O, single-use mutation authorization; C2 checks still required."""
        self._check()
        if (permit is None or permit is not self._pending or self._taken or self._dirty
                or request is not permit.request):
            return False
        channel = self._state["channels"]["notification"]
        if not channel["active"] or channel["episode"] != request.episode:
            return False
        if request.notification_id and (
                self._previous is None or self._previous.phase is not Phase.LIVE):
            return False
        self._taken = True
        return True

    def _result_fields(self, episode, *, delivered_class=None, acknowledge=False,
                       uncertain=False, recovered=False):
        """Called only by qualified compound transitions, never recognition."""
        channel = self._state["channels"]["notification"]
        if channel["episode"] != episode:
            return
        if channel["active"]:
            if delivered_class is not None:
                if type(delivered_class) is not int or not 0 <= delivered_class <= 9:
                    raise PersistenceError("invalid delivered class")
                highest = channel["highest_notified_class"]
                if highest is None or delivered_class > highest:
                    channel["highest_notified_class"] = delivered_class
                    channel["acknowledged"] = False
            if acknowledge and channel["highest_notified_class"] is not None:
                channel["acknowledged"] = True
            if uncertain:
                channel["delivery_uncertain_episode"] = episode
        if recovered and channel["delivery_uncertain_episode"] == episode:
            channel["delivery_uncertain_episode"] = None

    def finish(self, permit, disposition, *, qualified=False, acknowledge=False):
        """Apply a caller-qualified disposition once, not raw transport status."""
        self._check()
        if (permit is None or permit is not self._pending
                or type(disposition) is not PublicationDisposition
                or (not self._taken and disposition is not PublicationDisposition.NOT_SENT)):
            raise PersistenceError("unqualified publication disposition")
        if disposition is PublicationDisposition.NOT_SENT:
            record, self._live = self._previous, self._previous_live
        elif disposition is PublicationDisposition.RETIRED:
            record, self._live = None, None
        else:
            channel = self._state["channels"]["notification"]
            current = channel["active"] and channel["episode"] == permit.request.episode
            phase = Phase.LIVE if disposition is PublicationDisposition.LIVE and current else Phase.UNRESOLVED
            record, self._live = ExposureRecord(permit.request.episode, phase), permit
        if qualified:
            self._result_fields(
                permit.request.episode,
                delivered_class=permit.request.kp_class if disposition in (
                    PublicationDisposition.LIVE, PublicationDisposition.RETIRED) else None,
                acknowledge=acknowledge and disposition is PublicationDisposition.RETIRED,
                uncertain=disposition is PublicationDisposition.UNRESOLVED,
            )
        self._pending = self._previous = self._previous_live = None
        self._taken = False
        self._set_exposure(record)
        return self._save()

    def settle_previous(self, permit, *, retired, acknowledge=False, uncertain=False):
        """Qualify the original slot before a replacement reaches mutation."""
        self._check()
        if (permit is None or permit is not self._previous_live or self._pending is None
                or self._taken or self._previous is None):
            raise PersistenceError("previous exposure not eligible")
        episode = self._previous.episode
        self._result_fields(episode, acknowledge=retired and acknowledge,
                            uncertain=uncertain)
        if retired:
            self._previous = self._previous_live = self._live = None
        else:
            self._previous = ExposureRecord(episode, Phase.UNRESOLVED)
        # Keep the pending write-ahead fence until proven no-send.
        return self._save()

    def mark_unresolved(self, permit, *, uncertain=False):
        """Caller-qualified continuity loss; no retirement or new authority."""
        self._check()
        if permit is None or permit is not self._live or self._pending is not None:
            raise PersistenceError("continuity loss lacks matching exposure")
        record = self.exposure
        self._set_exposure(ExposureRecord(record.episode, Phase.UNRESOLVED))
        self._result_fields(record.episode, uncertain=uncertain)
        return self._save()

    def retire(self, permit, *, acknowledge=False, recovered=False):
        """Caller-qualified retirement of the complete matching exposure."""
        self._check()
        if permit is None or permit is not self._live or self._pending is not None:
            raise PersistenceError("retirement lacks current-process exposure authority")
        episode = self.exposure.episode
        self._result_fields(episode, acknowledge=acknowledge, recovered=recovered)
        self._live = None
        self._set_exposure(None)
        return self._save()
