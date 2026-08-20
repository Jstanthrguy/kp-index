# Space Weather Monitor 0.1.6

A compact Debian/XFCE GTK utility that monitors NOAA SWPC planetary Kp, three-hour forecasts, official geomagnetic messages, and the NOAA three-day probabilistic geomagnetic outlook.

## Included

- Compact GTK 3 monitor window with a continuous Kp color scale.
- Separate current three-hour authority, developing one-minute estimate, latest completed observation, warning, and alert-hold state.
- Stable `Data status` reporting that does not change to `Updating…` during automatic polling.
- Manual refresh activity shown only on the Refresh button.
- Explicit `CURRENT`, `PARTIAL`, `DEGRADED`, `STALE`, and `OFFLINE` source-health states.
- Details window with current authority, 24-hour observed peak, active warning, forecast maximum, official message text, and NOAA three-day probabilities.
- Independent visual, desktop-notification, and speech thresholds.
- NOAA alert, warning, watch, and sudden-impulse handling, with optional speech.
- Persistent deduplication, alert-state hold, threshold re-arm delay, optional repeats, quiet hours, and one-hour mute.
- Fully editable tabbed settings for Alerts, NOAA Messages, and Behavior; disabled outputs retain independently editable future values, and advanced source timing is collapsed by default.
- Local JSON configuration and state.
- Standalone read-only Kp history viewer with a factual historical graph and journal-order evidence.
- XFCE application launcher and optional session autostart.
- Separate desktop launcher for the operator-invoked history viewer.
- Offline unit tests, lifecycle contract tests, and NOAA-format fixtures.
- Terminal diagnostics for DNS, runtime/TLS details, and every NOAA source.

## NOAA sources

- Developing one-minute estimated Kp: `https://services.swpc.noaa.gov/json/planetary_k_index_1m.json`
- Latest completed three-hour observed Kp: `https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json`
- Observed/estimated/predicted three-hour Kp: `https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json`
- Official geomagnetic messages: `https://services.swpc.noaa.gov/products/alerts.json`
- Three-day deterministic and probabilistic geomagnetic outlook: `https://services.swpc.noaa.gov/text/3-day-geomag-forecast.txt`

The three-day outlook publishes mutually exclusive daily categories: Active, Minor storm, Moderate storm, and Strong–Extreme storm. The Details window also presents those categories as cumulative Kp thresholds (`Kp ≥4`, `Kp ≥5`, `Kp ≥6`, and `Kp ≥7`) and labels that conversion explicitly.

## Changes in 0.1.6

- Preserve the accepted 0.1.5 lifecycle and shutdown path unchanged.
- Remove dependency-based sensitivity locks from threshold, official-message speech, and quiet-hour values.
- Make every visible settings control explicitly sensitive, focusable, and editable.
- Add separate Apply and Save actions with visible saved/unsaved/validation feedback.
- Keep Apply in the dialog so multiple groups can be changed and verified without closing it.
- Add speech-rate and network-timeout controls to the existing tab structure.
- Apply settings without forcing an unnecessary NOAA refresh.
- Add an isolated graphical `--settings-smoke-test` that changes controls, saves them, reloads them, and exits without touching the operator configuration.
- Expand offline regression coverage to 48 tests.

## Debian 12 dependencies

```bash
sudo apt install python3-gi gir1.2-gtk-3.0 libnotify-bin speech-dispatcher
```

Optional warning sound support:

```bash
sudo apt install libcanberra-gtk3-module
```

## Validate

```bash
./run-tests.sh
```

## Diagnose NOAA connectivity

```bash
space-weather-monitor --diagnose
```

The diagnostic does not start GTK. It checks DNS and reports minute Kp, observed Kp, three-hour forecast, three-day outlook, alerts, operational Kp selection, and alert-state hold separately.

## Verify clean shutdown

Run this from a terminal on the graphical desktop:

```bash
space-weather-monitor --shutdown-smoke-test
```

The window opens briefly, requests the same shutdown path used by the title-bar close button, and must return to the shell with:

```text
SHUTDOWN_SMOKE_TEST=WINDOW_STARTED
SHUTDOWN_SMOKE_TEST=REQUEST_CLOSE
SHUTDOWN_SMOKE_TEST=PASS
```

Normal close methods are the title-bar **X**, `Ctrl+Q`, `Ctrl+C` from the launching terminal, or `SIGTERM`. No `pkill` should be required.

## Verify settings controls and persistence

Close the normal monitor, then run:

```bash
space-weather-monitor --settings-smoke-test
```

This uses temporary XDG configuration, state, and data directories. It opens the real GTK settings dialog, changes representative controls from all three tabs, saves and reloads them, closes, and must print:

```text
SETTINGS_SMOKE_TEST=WINDOW_STARTED
SETTINGS_SMOKE_TEST=DIALOG_OPENED
SETTINGS_SMOKE_TEST=CONTROLS_PASS
SETTINGS_SMOKE_TEST=PERSISTENCE_PASS
SETTINGS_SMOKE_TEST=PASS
```

The test cannot alter `~/.config/space-weather-monitor/config.json`.

## Install or upgrade

Without autostart:

```bash
./install.sh
```

With XFCE session autostart:

```bash
./install.sh --enable-autostart
```

Existing configuration and state remain under their XDG paths. Installing without `--enable-autostart` does not recreate a removed autostart entry.

Launch:

```bash
space-weather-monitor
```

Open the standalone read-only history viewer from its separate desktop launcher
or run:

```bash
kp-history-sidecar
```

The viewer consumes the persisted Kp history journal written by Space Weather
Monitor. It does not fetch NOAA data or act as another monitoring client.

## Local files

```text
~/.config/space-weather-monitor/config.json
~/.local/state/space-weather-monitor/state.json
~/.local/state/space-weather-monitor/kp_history.jsonl
~/.local/share/space-weather-monitor/
~/.local/bin/space-weather-monitor
~/.local/bin/kp-history-sidecar
~/.local/share/applications/space-weather-monitor.desktop
~/.local/share/applications/kp-history-sidecar.desktop
```

## Uninstall

Retain configuration and state:

```bash
./uninstall.sh
```

Remove configuration and state as well:

```bash
./uninstall.sh --purge
```

## Current boundary

Version 0.1 intentionally excludes IMF/Bz, solar-wind speed and density, aurora visibility modeling, location-aware night/cloud evaluation, and flight-safety assertions. Kp and NOAA geomagnetic products are displayed as situational information, not as a substitute for aircraft, GNSS, or operator guidance.
