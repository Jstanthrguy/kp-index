# Kp Index — Space Weather Monitor

**Version 0.2.2 · Python / GTK 3 · Debian 12 / XFCE**

Kp Index is a local-first desktop space weather monitor that continuously retrieves NOAA Space Weather Prediction Center (SWPC) planetary Kp observations, forecasts and official geomagnetic messages. It provides configurable visual, desktop and spoken storm alerts, panel residency and persistent observational history.

Designed for amateur radio operators, aurora observers, space weather enthusiasts and Linux desktop users. No account or cloud service is required; configuration and history remain local. NOAA data retrieval requires an Internet connection.

Debian 12/XFCE is the qualified desktop environment. Other environments have not been independently qualified. Kp Index is an independent utility, not an official NOAA product.

## Features

- Current three-hour operational Kp, separate developing one-minute trend, completed observations, active warnings and retained storm holds.
- Clearly separated future forecast and watch context, source health, checked age and detailed NOAA probabilities.
- Independent visual, desktop-notification and speech thresholds; configurable re-arm, repeat, quiet hours, mute and official-message handling.
- Asynchronous notification and audio delivery, same-episode notification replacement, acknowledgment and escalation tracking, durable notification exposure protection and bounded shutdown.
- Panel residency with pause, resume, check now, history and explicit quit; configurable appearance and login startup.
- Read-only history viewer with a 48-hour default, additional 6/12/24/72-hour, 7/14/27/30/90-day, calendar-based and All views, interval navigation, and sortable journal details. Observation gaps are not filled or interpolated.
- Local configuration, recognition state and history; offline tests and NOAA connectivity diagnostics.

## NOAA sources

- Developing one-minute estimated Kp: `https://services.swpc.noaa.gov/json/planetary_k_index_1m.json`
- Latest completed three-hour observed Kp: `https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json`
- Observed/estimated/predicted three-hour Kp: `https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json`
- Official geomagnetic messages: `https://services.swpc.noaa.gov/products/alerts.json`
- Three-day deterministic and probabilistic geomagnetic outlook: `https://services.swpc.noaa.gov/text/3-day-geomag-forecast.txt`

The three-day outlook publishes mutually exclusive daily categories: Active, Minor storm, Moderate storm, and Strong–Extreme storm. The Details window also presents those categories as cumulative Kp thresholds (`Kp ≥4`, `Kp ≥5`, `Kp ≥6`, and `Kp ≥7`) and labels that conversion explicitly.

## Debian 12 dependencies

Install the required GTK bindings and the supported desktop/audio tools:

```bash
sudo apt install python3-gi gir1.2-gtk-3.0 libnotify-bin speech-dispatcher
```

An XFCE graphical session with a session D-Bus and a notification daemon is needed for normal operation. For optional warning sounds on Debian 12, install the package providing `canberra-gtk-play`:

```bash
sudo apt install gnome-session-canberra
```

Speech requires a functioning Speech Dispatcher backend. Audio completion is backend-level evidence, not proof of audible playback.

## Validate the source

```bash
sha256sum --strict -c SHA256SUMS
PYTHONDONTWRITEBYTECODE=1 ./run-tests.sh
```

Version 0.2.2 corrects delayed panel readiness at login: start-hidden waits up to 15 seconds for a usable panel, then shows the main window only if necessary. It was qualified with 837 offline tests, a targeted live deployment and an operator-verified Debian 12/XFCE reboot. Version 0.2.1 was qualified with 832 offline tests and native GTK history rendering, navigation and sorting checks. Version 0.2.0 was qualified with 826 offline tests. Native GTK, D-Bus notification replacement/dismissal and audio backends were separately exercised on Debian 12/XFCE. These checks do not establish compatibility with every desktop or notification daemon.

## Install or upgrade

Use a terminal as your normal desktop user, not root. Quit any running monitor explicitly (panel **Quit** or Ctrl+Q); the title-bar X may only hide it. Also close the history viewer before replacing or removing the installed package. Do not start either application during installation or state maintenance.

For an upgrade, first back up the existing installed package, command and desktop launchers, autostart entry, configuration, state and history, with the old writer stopped. Preserve exact bytes and verify your backup. The installer backs up the previous package only, not the complete state and launcher boundary.

```bash
./install.sh
```

The installer copies the whole package and creates two launchers. It does not initialize, migrate or abandon notification state. Use the absolute launcher path below if your local bin directory is not on PATH. Leave login startup disabled until state admission and a normal launch have succeeded; manage login startup from the application's Settings thereafter. Existing autostart entries are not removed by a plain installation. The older installer `--enable-autostart` option writes a desktop entry directly; prefer the application's managed setting. Do not overwrite an unrelated autostart entry.

### First run and state admission

With all monitor processes stopped:

```bash
"$HOME/.local/bin/space-weather-monitor" --state-status
```

This prints JSON with `status`, `sha256`, `exposure`, `uncertain_episode` and `detail`. Inspection acquires the canonical state lock and may create its directory and lock file. Read the status field, not just the command exit code.

| Status | Action |
| --- | --- |
| `missing` | Explicitly initialize only if this is genuinely a new installation. |
| `legacy` | Back up the exact legacy bytes and migrate only after stopping the old writer. |
| `valid` | Review exposure and uncertainty; no initialization or migration is needed. |
| `invalid` or `io_error` | Stop and investigate or restore a verified compatible backup. Do not discard state. |

For a genuinely new installation:

```bash
"$HOME/.local/bin/space-weather-monitor" --initialize-state
```

For an existing legacy state, substitute the exact SHA-256 printed by the preceding inspection (64 hexadecimal characters):

```bash
"$HOME/.local/bin/space-weather-monitor" --migrate-state SHA256 --legacy-stopped
```

Migration preserves existing recognition and unrelated state fields. The old writer does not honor the new lock; the confirmation flag is not a process detector. Migration of a positive historical notification episode conservatively records unresolved exposure, even when acknowledged or inactive.

### Unresolved notification exposure

A valid state may contain a non-null exposure or uncertain episode. Uncertain ownership fences notification delivery; it is not proof that a previous popup has disappeared. Do not guess notification IDs, delete the lock file, clear state or launch an older writer against migrated state. If a historical exposure cannot be safely reconciled and you explicitly accept the residual risk of duplicate or still-visible notifications, inspect the stopped state again and use its exact **current** SHA-256:

```bash
"$HOME/.local/bin/space-weather-monitor" --abandon-exposure SHA256 --accept-residual-risk
```

Abandonment is an explicit recorded decision, not proven popup retirement. It preserves the episode and acknowledgment and clears the exposure and delivery-uncertainty fields. It must not be an automatic upgrade step. Verify the resulting admission with `--state-status`.

### Launch

From your normal graphical desktop session, with its session D-Bus available:

```bash
"$HOME/.local/bin/space-weather-monitor"
```

Normal monitoring requires valid state and exclusive state-path ownership. The history viewer is a separate read-only application, invoked from its desktop launcher or:

```bash
"$HOME/.local/bin/kp-history-sidecar"
```

It reads the persisted journal without fetching NOAA or acting as a second monitor. Named intervals initially end at the present UTC time; Previous and Next move through adjacent intervals, and Present returns to the current interval without rereading the journal. Reopen the viewer to read newly persisted records. Longer presets are enabled when the retained history supports them.

The 27-day view is a fixed 648-hour observational window, not an analytical or predictive solar-cycle model. The All view includes every accepted record. The table follows the selected interval and defaults to newest observation first; click column headers to change or reverse sorting. Sorting affects only the table, not the chronological graph or the persisted journal. Authority revisions and provisional records retain their provenance, and missing accepted three-hour periods are not bridged.

### Rollback

Stop the monitor and history viewer before rollback. Do not simply start the legacy executable against migrated state: it may discard new exposure fields. Preserve the current state, configuration, history and abandonment evidence before restoring any older package. Review how to reconcile intervening observations and notification recognition with the verified pre-upgrade backup. Do not blindly overwrite new history or replay alerts. A rollback of the package alone is insufficient.

## Desktop verification

From the graphical session, with the normal monitor closed for a straightforward test:

```bash
"$HOME/.local/bin/space-weather-monitor" --shutdown-smoke-test
"$HOME/.local/bin/space-weather-monitor" --settings-smoke-test
```

These separate application IDs use temporary XDG config, state, data and cache directories and do not fetch NOAA or publish manual outputs. The shutdown test must emit `SHUTDOWN_SMOKE_TEST=PASS`; the settings test must emit `SETTINGS_SMOKE_TEST=PASS`, following its control and persistence checks. Quit explicitly via panel Quit, Ctrl+Q, Ctrl+C in the launch terminal, or SIGTERM. Title-bar close hides the window when a usable panel icon exists. A failed retirement is not a successful shutdown.

For live network diagnostics (does not start GTK, makes NOAA requests):

```bash
"$HOME/.local/bin/space-weather-monitor" --diagnose
```

## Local files

Default paths, subject to XDG overrides:

```text
~/.config/space-weather-monitor/config.json
~/.local/state/space-weather-monitor/state.json
~/.local/state/space-weather-monitor/state.json.lock
~/.local/state/space-weather-monitor/kp_history.jsonl
~/.local/share/space-weather-monitor/
~/.local/bin/space-weather-monitor
~/.local/bin/kp-history-sidecar
~/.local/share/applications/space-weather-monitor.desktop
~/.local/share/applications/kp-history-sidecar.desktop
~/.config/autostart/space-weather-monitor.desktop
```

The state lock inode is persistent; normal process exit releases the kernel lock, not the file itself.

## Uninstall

Stop both applications first. To retain configuration, state and history:

```bash
./uninstall.sh
```

The optional `--purge` argument also deletes the local configuration and state directory, including history. Back up all records before intentionally purging.

## Current boundary

This utility excludes IMF/Bz, solar-wind modeling, aurora visibility modeling, local sky/cloud evaluation and flight-safety assertions. Kp and NOAA geomagnetic products are situational information, not a substitute for aircraft, GNSS or operator guidance.

## License

The application is licensed under the GNU General Public License, version 3 only (GPL-3.0-only). See [LICENSE](LICENSE). Independently distributed system dependencies retain their own licenses.
