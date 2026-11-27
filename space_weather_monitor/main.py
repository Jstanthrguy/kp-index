from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from .config import state_path
from .runtime_bootstrap import BootstrapError, RuntimeBootstrap


def _existing_anchor(path):
    anchor = path.parent.absolute()
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    return anchor


def _parser():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--diagnose", action="store_true")
    modes.add_argument("--state-status", action="store_true")
    modes.add_argument("--initialize-state", action="store_true")
    modes.add_argument("--migrate-state", metavar="SHA256")
    modes.add_argument("--abandon-exposure", metavar="SHA256")
    modes.add_argument("--shutdown-smoke-test", action="store_true")
    modes.add_argument("--settings-smoke-test", action="store_true")
    parser.add_argument("--legacy-stopped", action="store_true",
                        help="confirm the old nonparticipating writer is stopped")
    parser.add_argument("--accept-residual-risk", action="store_true",
                        help="confirm abandonment is not proven popup retirement")
    return parser


def _report(admission):
    print(json.dumps({
        "status": admission.status.value,
        "sha256": admission.sha256,
        "exposure": admission.exposure.to_json() if admission.exposure else None,
        "uncertain_episode": admission.uncertain_episode,
        "detail": admission.detail,
    }, sort_keys=True), flush=True)


def main() -> int:
    parser = _parser()
    try:
        options = parser.parse_args(sys.argv[1:])
    except SystemExit as exc:
        return int(exc.code)
    if (options.legacy_stopped and options.migrate_state is None
            or options.accept_residual_risk and options.abandon_exposure is None):
        print("Confirmation flag requires its matching maintenance command.", file=sys.stderr)
        return 2
    if options.diagnose:
        from .diagnostics import run_diagnostics

        return run_diagnostics()

    shutdown_smoke_test = options.shutdown_smoke_test
    settings_smoke_test = options.settings_smoke_test
    smoke = shutdown_smoke_test or settings_smoke_test
    maintenance = (options.state_status or options.initialize_state
                   or options.migrate_state is not None or options.abandon_exposure is not None)
    temporary_directory: tempfile.TemporaryDirectory[str] | None = None
    previous_environment: dict[str, str | None] = {}
    try:
        if smoke:
            temporary_directory = tempfile.TemporaryDirectory(prefix="space-weather-smoke-")
            for name, leaf in (
                ("XDG_CONFIG_HOME", "config"),
                ("XDG_STATE_HOME", "state"),
                ("XDG_DATA_HOME", "data"),
                ("XDG_CACHE_HOME", "cache"),
            ):
                previous_environment[name] = os.environ.get(name)
                path = os.path.join(temporary_directory.name, leaf)
                os.makedirs(path, exist_ok=True)
                os.environ[name] = path

        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        if not maintenance and not address:
            raise BootstrapError("explicit session-bus address required")
        path = state_path().absolute()
        with RuntimeBootstrap(path, anchor=_existing_anchor(path)) as bootstrap:
            if options.state_status:
                _report(bootstrap.inspect())
                return 0
            if options.initialize_state:
                bootstrap.initialize_fresh(confirmed=True)
            elif options.migrate_state is not None:
                bootstrap.migrate_legacy(options.migrate_state, legacy_stopped=options.legacy_stopped)
            elif options.abandon_exposure is not None:
                bootstrap.abandon(options.abandon_exposure, confirmed=options.accept_residual_risk)
            if maintenance:
                _report(bootstrap.inspect())
                return 0
            if smoke:
                bootstrap.initialize_fresh(confirmed=True)

            # Only the registered local GTK activation may issue the journal.
            from .audio_executor import AudioExecutor
            from .notification_live_adapter import NotificationLiveAdapter
            from .operational_outputs import OperationalOutputs
            from .output_dispatcher import Outcome, Status
            from .notification_persistence import LoadStatus
            admission = bootstrap.inspect()
            if admission.status is not LoadStatus.VALID:
                raise BootstrapError(f"startup state not qualified: {admission.status.value}: {admission.detail}")
            try:
                from .app import SpaceWeatherApplication
            except (ImportError, ValueError) as exc:
                print("Space Weather Monitor could not load GTK. Install: "
                      "python3-gi gir1.2-gtk-3.0", file=sys.stderr)
                print(f"Details: {exc}", file=sys.stderr)
                return 2

            def output_factory(config):
                journal = bootstrap.open_journal()
                # Smoke modes cannot execute audio even if a caller were to
                # bypass the window's non-monitoring action guards.
                audio = (lambda *_: Outcome(Status.FAILED, True, "smoke audio disabled")) if smoke else AudioExecutor()
                return OperationalOutputs(
                    journal, config, audio,
                    notification_factory=lambda j, **kw: NotificationLiveAdapter(j, address, **kw))

            application = SpaceWeatherApplication(
                shutdown_smoke_test=shutdown_smoke_test,
                settings_smoke_test=settings_smoke_test,
                output_factory=output_factory,
            )
            result = int(application.run([sys.argv[0]]))
            if settings_smoke_test and not application.settings_smoke_test_passed:
                return 1
            return result
    except (BootstrapError, OSError, ValueError) as exc:
        print(f"Startup refused: {exc}", file=sys.stderr, flush=True)
        return 2
    finally:
        if temporary_directory is not None:
            for name, previous in previous_environment.items():
                if previous is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = previous
            temporary_directory.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
