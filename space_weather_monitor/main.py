from __future__ import annotations

import os
import sys
import tempfile


def main() -> int:
    args = list(sys.argv[1:])
    if "--diagnose" in args:
        from .diagnostics import run_diagnostics

        return run_diagnostics()

    shutdown_smoke_test = "--shutdown-smoke-test" in args
    settings_smoke_test = "--settings-smoke-test" in args
    if shutdown_smoke_test and settings_smoke_test:
        print("Choose only one smoke-test mode.", file=sys.stderr)
        return 2

    temporary_directory: tempfile.TemporaryDirectory[str] | None = None
    previous_environment: dict[str, str | None] = {}
    if settings_smoke_test:
        temporary_directory = tempfile.TemporaryDirectory(prefix="space-weather-settings-test-")
        for name, leaf in (
            ("XDG_CONFIG_HOME", "config"),
            ("XDG_STATE_HOME", "state"),
            ("XDG_DATA_HOME", "data"),
        ):
            previous_environment[name] = os.environ.get(name)
            path = os.path.join(temporary_directory.name, leaf)
            os.makedirs(path, exist_ok=True)
            os.environ[name] = path

    try:
        try:
            from .app import SpaceWeatherApplication
        except (ImportError, ValueError) as exc:
            print(
                "Space Weather Monitor could not load GTK. Install: "
                "python3-gi gir1.2-gtk-3.0",
                file=sys.stderr,
            )
            print(f"Details: {exc}", file=sys.stderr)
            return 2

        application = SpaceWeatherApplication(
            shutdown_smoke_test=shutdown_smoke_test,
            settings_smoke_test=settings_smoke_test,
        )
        application_argv = [
            sys.argv[0],
            *(
                arg
                for arg in args
                if arg not in ("--shutdown-smoke-test", "--settings-smoke-test")
            ),
        ]
        result = int(application.run(application_argv))
        if settings_smoke_test and not application.settings_smoke_test_passed:
            return 1
        return result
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
