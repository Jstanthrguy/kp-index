# Kp Index Landing Page Refactor

## Phase 1 Read-Only Architecture Audit

### Accepted authority

    PHASE_1_READ_ONLY_AUDIT=PASS
    BASELINE_VERSION=0.1.6
    BASELINE_COMMIT=5cfd6b87a01e6e913bdbe9be43732b5bf8ef8b3c
    BASELINE_TAG=baseline-v0.1.6
    ACTIVE_BRANCH=landing-page-refactor
    VERSION_CONTROL=LOCAL_GIT_ONLY
    GIT_REMOTE_CONFIGURED=false
    INSTALLED_DAILY_DRIVER_PROTECTED=true

Development repository:

    $HOME/path/to/kp_index

Installed daily driver:

    $HOME/.local/share/space-weather-monitor

Command launcher:

    $HOME/.local/bin/space-weather-monitor

Desktop launcher:

    $HOME/.local/share/applications/space-weather-monitor.desktop

No GitHub publication, Git remote, push, or network repository authority is
permitted in this lane.

## Audit scope

The accepted v0.1.6 source and test suite were reviewed for:

- Kp authority selection;
- completed-observation and NOAA-warning holds;
- snapshot data ownership;
- landing-page construction;
- presentation decisions;
- details-window duplication;
- Kp color interpolation;
- settings persistence;
- refresh ownership;
- shutdown ownership;
- regression boundaries.

No implementation files were changed during the audit.

## Existing data authority

### Primary Kp

The authoritative primary display value is `SpaceWeatherSnapshot.kp`.

The accepted selection order is:

1. current NOAA three-hour estimated or observed point;
2. latest completed three-hour observation;
3. developing one-minute estimate as a provisional fallback only.

The landing-page refactor must not create a second independent primary-value
selector.

### Developing one-minute estimate

`SpaceWeatherSnapshot.minute_kp` is provisional trend context.

It does not independently trigger authoritative threshold notifications, replace
a valid three-hour value, downgrade an active hold, or re-arm an alert.

### Completed observation and operational hold

`authoritative_hold()` preserves an operational storm-state floor from:

- a recently completed storm-level observation;
- an active NOAA Kp warning through its validity period.

The hold does not replace the primary numeric Kp.

The redesigned landing page must show the hold separately and explain its
reason.

### Supporting summaries

The existing source already provides reusable calculations for:

- strongest active warning;
- highest recent observed value;
- highest future forecast value;
- current watch;
- NOAA outlook probabilities;
- cumulative Kp-threshold probabilities.

GTK widgets must not independently recalculate these authorities.

## Current presentation architecture

### Main GTK window

`space_weather_monitor/app.py::MonitorWindow` currently owns:

- application widget construction;
- refresh scheduling;
- refresh worker integration;
- snapshot application;
- alert delivery;
- state persistence;
- settings and details dialogs;
- mute and test controls;
- presentation decisions;
- shutdown preparation;
- final application quit.

### Landing-page construction

`MonitorWindow._build_ui()` constructs the complete current landing page.

The page presents coherent information, but several different authorities receive
similar visual weight.

### Landing-page rendering

`MonitorWindow._render()` currently performs both semantic resolution and direct
widget mutation.

It determines:

- primary authority wording;
- primary number markup;
- G-scale wording;
- operational-hold wording;
- status wording and CSS;
- interval text;
- developing estimate text;
- completed observation text;
- warning text;
- forecast text;
- official-message text;
- source-health text;
- diagnostic tooltip content.

This coupling is the main refactor target.

### Details dialog

The Details dialog separately computes some summaries also shown by the main
window. Shared concepts should eventually consume one deterministic presentation
model.

### Data-health presentation

`space_weather_monitor/presentation.py` already distinguishes:

- CURRENT;
- PARTIAL;
- DEGRADED;
- STALE;
- OFFLINE.

Refresh activity is correctly separate from data health.

### Color behavior

`space_weather_monitor/util.py` already provides continuous Kp 0 through 9 color
interpolation.

The redesign should extend that accepted scale into card-level visual state
rather than introduce an unrelated color authority.

### Settings

The current settings architecture supports editable controls, validation,
Apply, Save, JSON persistence, default merging, and isolated smoke testing.

Appearance controls can be added in a later lane without replacing the settings
system.

### Lifecycle

The accepted lifecycle contract includes:

- one-shot initial idle refresh;
- independent periodic refresh callback;
- bounded background worker behavior;
- ignored results after shutdown begins;
- shared close, Ctrl+Q, SIGINT, and SIGTERM quit path;
- explicit removal of refresh sources;
- best-effort state save;
- explicit GTK application quit.

This lifecycle is protected.

## Audit findings

### Finding 1

The NOAA data and authority model are coherent. A data-engine rewrite is not
required.

### Finding 2

The principal problem is presentation coupling inside the GTK window rather than
missing information.

### Finding 3

The primary number and operational hold must remain distinct.

The primary number, G-scale label, interval, and primary color must represent the
same Kp authority.

A stronger hold must appear as a separate badge, border, or accent with an
explicit reason.

### Finding 4

Main-page and Details summaries should share a GTK-independent resolved
presentation model.

### Finding 5

Gradient work should extend the existing continuous Kp scale.

### Finding 6

Refresh, notification, speech, persistence, and shutdown ownership should remain
unchanged during Lane A.

## Protected boundary

The following remain protected unless a separately demonstrated defect requires
change:

- `space_weather_monitor/alert_engine.py`;
- `space_weather_monitor/notifiers.py`;
- primary selection behavior in `space_weather_monitor/noaa_client.py`;
- operational-hold behavior in `space_weather_monitor/noaa_client.py`;
- `space_weather_monitor/main.py`;
- `space_weather_monitor/diagnostics.py`;
- refresh timer and worker ownership;
- shutdown ownership;
- installation scripts;
- installed daily driver.

## Lane A implementation boundary

Lane A introduces a deterministic GTK-independent presentation model and focused
tests.

Lane A must not:

- rebuild the GTK landing page;
- modify installed application files;
- alter NOAA acquisition;
- alter primary Kp selection;
- alter operational-hold behavior;
- alter alert triggering or re-arming;
- alter notification or speech delivery;
- alter refresh scheduling;
- alter shutdown behavior;
- add appearance settings;
- configure a Git remote;
- stage or commit changes under Codex authority.

## Audit conclusion

    DATA_ENGINE_REWRITE_REQUIRED=false
    ALERT_ENGINE_REWRITE_REQUIRED=false
    LIFECYCLE_REWRITE_REQUIRED=false
    PRESENTATION_MODEL_REQUIRED=true
    CARD_GUI_REFACTOR_REQUIRED=true
    GRADIENT_ENGINE_EXTENSION_REQUIRED=true
    FIRST_IMPLEMENTATION_LANE=LANE_A_PRESENTATION_STATE
