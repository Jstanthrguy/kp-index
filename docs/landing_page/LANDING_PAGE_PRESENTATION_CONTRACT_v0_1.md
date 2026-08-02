# Kp Index Landing Page Presentation Contract v0.1

## Purpose

The landing page must let the operator understand the present geomagnetic
condition without reading every row or inferring which displayed value controls
the application.

The redesign must preserve the accepted v0.1.6 authority model.

## Core authorities

### Primary operational Kp

The primary operational Kp is `SpaceWeatherSnapshot.kp`.

It owns:

- the hero number;
- the hero authority label;
- the hero interval;
- the primary G-scale classification;
- the primary Kp color.

### Developing one-minute estimate

`SpaceWeatherSnapshot.minute_kp` is provisional trend context.

It must not independently:

- replace a valid three-hour authority;
- trigger an authoritative threshold state;
- downgrade a held state;
- re-arm threshold notifications.

### Latest completed observation

`SpaceWeatherSnapshot.observed_kp` is supporting evidence and may contribute to
the accepted temporary operational hold.

### Operational hold

The hold is represented by:

- `SpaceWeatherSnapshot.hold_kp_class`;
- `SpaceWeatherSnapshot.hold_reason`.

A hold is an operational floor, not a replacement primary measurement.

### Active warning

The active-warning summary must represent the strongest currently valid NOAA Kp
warning.

### Watch and outlook

A watch and three-day outlook represent future context.

They must not be presented as current measured conditions.

### Data health

The accepted health states are:

- CURRENT;
- PARTIAL;
- DEGRADED;
- STALE;
- OFFLINE.

Refresh activity is not a health state.

## Visual hierarchy

### Level 1 — Immediate condition

The hero area must show:

- primary authority label;
- primary Kp number;
- G-scale classification for that number;
- primary interval or timestamp;
- provisional, stale, or offline qualification when applicable;
- stronger operational hold when present.

### Level 2 — Decision context

The supporting summary must independently show:

- developing one-minute estimate;
- latest completed observation;
- active warning;
- 24-hour forecast maximum.

### Level 3 — Supporting evidence

The page may summarize:

- current watch;
- outlook probabilities;
- latest official geomagnetic message;
- data health.

Complete source diagnostics and full official-message text may remain in Details.

## Presentation invariants

### One authority owns the hero

The hero number must be derived from `snapshot.kp`.

### Hero semantics remain consistent

The hero number, authority label, interval, G-scale label, and primary color must
all represent the same Kp value.

### Held state remains separate

When the held class exceeds the primary Kp class:

- the primary number remains unchanged;
- the primary G-scale remains tied to the primary value;
- the hold appears as a separate badge or semantic accent;
- the hold reason is visible or directly accessible;
- the interface must not imply that the primary value equals the held class.

### Provisional data remains explicit

A minute-only fallback must be labeled provisional and non-authoritative for
threshold alerts.

### Forecast is not current condition

Forecast maximums, watches, and outlook probabilities must not control the hero
number or primary gradient.

### Active warning is explicit

An active warning should show, when available:

- threshold Kp;
- NOAA G scale;
- validity end.

### Probability semantics remain valid

Cumulative thresholds must be monotonic:

    P(Kp >= 4) >= P(Kp >= 5)
    P(Kp >= 5) >= P(Kp >= 6)
    P(Kp >= 6) >= P(Kp >= 7)

Cumulative values must be identified as calculations derived from NOAA daily
probability categories.

### Color is supplementary

All important states must remain understandable through text, numbers, labels,
and icons without relying solely on color.

### Refresh preserves last-known health

A request in progress may change the Refresh control, but it must not erase the
last completed data-health state.

### Partial source failure preserves valid primary data

A failed supporting source must not invalidate a fresh usable primary Kp.

## Required GTK-independent state

Lane A should introduce immutable structures conceptually equivalent to:

    LandingPageState
      hero
        available
        value
        value_text
        authority_label
        interval_text
        kp_class
        g_level
        g_label
        provisional
        stale
        primary_color
      operational_hold
        active
        kp_class
        g_level
        label
        reason
      developing_minute
      completed_observation
      active_warning
      forecast_maximum
      current_watch
      outlook
      official_message
      data_health

Exact names may differ when justified by clarity and testability.

The presentation module must not import GTK.

## Builder contract

One deterministic builder should resolve landing-page state from:

- `SpaceWeatherSnapshot`;
- configuration needed for presentation;
- an explicit `now` value.

The builder must not fetch data, mutate persistent state, trigger alerts, or
perform GTK operations.

Time-dependent behavior must be testable without reliance on the wall clock.

## Required reference states

Focused tests must cover at least:

### QUIET_CURRENT

Fresh three-hour primary value, below elevated activity, with no hold or active
warning.

### ELEVATED_CURRENT

Fresh three-hour primary value at elevated but sub-G1 activity.

### ACTIVE_G1

Primary Kp class 5 with G1 classification.

### ACTIVE_G2

Primary Kp class 6 with G2 classification.

### CURRENT_WITH_STRONGER_HOLD

A primary value below the held class, with the primary retained and hold reason
represented separately.

### COMPLETED_OBSERVATION_FALLBACK

No current three-hour point, completed observation selected, and fallback
authority explicit.

### MINUTE_ONLY_PROVISIONAL

No usable three-hour authority, minute estimate selected, provisional state
explicit, and non-alerting authority preserved.

### STALE_PRIMARY

The selected primary exceeds its accepted freshness interval.

### PARTIAL_SUPPORTING_SOURCES

Primary data remains usable while one or more optional sources have failed.

### OFFLINE

No usable primary Kp exists.

### ACTIVE_WARNING

The strongest valid warning is represented with threshold, scale, and validity
when available.

### CURRENT_WATCH

A current or upcoming watch is represented as future context without altering
the hero authority.

### OUTLOOK_PROBABILITIES

Cumulative threshold probabilities are represented correctly and remain
monotonic.

## Lane A color boundary

Lane A may expose the existing primary Kp color in the presentation model.

Lane A does not implement:

- GTK gradients;
- palette presets;
- contrast calculation;
- gradient-strength controls;
- appearance settings.

A held state may expose a semantic severity class for later border or badge use,
but it must not replace the primary Kp color.

## Lane A acceptance criteria

Lane A is accepted only when:

1. a GTK-independent landing-page presentation model exists;
2. one deterministic builder resolves it from snapshot, configuration, and
   explicit time;
3. primary Kp authority is not independently reselected;
4. held state remains distinct from the primary value;
5. active warning, forecast maximum, watch, outlook, official message, and data
   health are represented;
6. required reference-state tests pass;
7. all existing 48 baseline tests pass;
8. installed application files remain untouched;
9. no Git remote is configured;
10. refresh, notification, speech, persistence, and shutdown behavior remain
    unchanged;
11. Codex leaves all implementation changes unstaged and uncommitted for
    independent review.

## Deferred lanes

The following remain deferred:

- GTK card layout;
- resizable and scrollable main window;
- gradient backgrounds;
- automatic foreground contrast;
- palette presets;
- appearance settings;
- reduced-effects controls;
- live visual review;
- candidate installation;
- daily-driver promotion.
