# Changelog

## 0.2.2 — 2026-11-29

- Fix a login startup race that could show the main window despite the start-hidden preference.
- Check actual panel readiness every 250 ms for up to 15 seconds, retaining the visible fallback if no usable panel is established.
- Preserve independent acquisition, existing alerting, history, configuration and shutdown behavior.
- Qualify 837 offline tests, targeted live deployment and an operator-verified clean T580/XFCE reboot.

## 0.2.1 — 2026-11-27

- Add 27-day and 90-day history presets, adjacent interval navigation and return to present while preserving the 48-hour default.
- Improve historical plot readability with density-sensitive markers, thin factual traces, UTC axis divisions and G1–G5 references.
- Synchronize the journal table with the displayed interval; default to newest observation first and support typed, reversible column sorting with provenance retained.
- Preserve all accepted journal records and coverage gaps without changing acquisition, alerts or persistence.
- Qualify 832 offline tests and native GTK history rendering, navigation and column sorting; verify a targeted two-module deployment with the monitor left running.

## 0.2.0 — 2026-11-27

- Add the operational landing page, appearance settings, panel residency and checked-age semantics.
- Add standalone factual Kp history journaling and present-anchored 6/12/24/48/72-hour viewing, defaulting to 48 hours with explicit coverage gaps.
- Isolate asynchronous notification and audio delivery from the GTK refresh path.
- Qualify same-episode notification replacement, acknowledgment, escalation and bounded cleanup with explicit transport ownership.
- Preserve notification exposure across restart with durable state commits, exclusive canonical state-path admission and explicit initialization, migration and abandonment commands.
- Bound shutdown and retire owned output work before reporting success; preserve the existing NOAA authority and independent threshold semantics.
- Qualify 826 offline tests, native GTK integration, actual XFCE notification and audio backends, and local daily-driver deployment with verified history/configuration preservation.
- Document fresh installation, stopped-writer upgrades and rollback constraints.

## 0.1.6 — 2026-08-02

- Preserve the accepted 0.1.5 shutdown implementation.
- Remove settings sensitivity coupling that prevented disabled output channels and quiet-hour values from being preconfigured.
- Make all visible controls explicitly sensitive, focusable, and editable.
- Add Apply and Save actions with in-dialog state and validation feedback.
- Add editable speech-rate and network-timeout values.
- Apply configuration without an unnecessary network refresh.
- Add an isolated GTK `--settings-smoke-test` with control-change and persistence verification.
- Expand offline tests from 42 to 48.

## 0.1.5 — 2026-08-02

- Fix an unbounded GLib idle-refresh source caused by using `refresh()` directly as the initial idle callback while it returned `True`.
- Separate one-shot initial refresh from the repeating poll timer.
- Add explicit title-bar close and destroy handlers with timer removal, late-result suppression, state save, window destruction, and application quit.
- Route `Ctrl+Q`, `SIGINT`, and `SIGTERM` through the same shutdown path.
- Destroy Settings and Details dialogs with their parent window.
- Add a graphical `--shutdown-smoke-test` that proves the process exits through GTK shutdown.
- Add installer refusal when an older monitor process is still running.
- Expand offline tests from 36 to 42.

## 0.1.4 — 2026-08-02

- Remove `Updating…` from the Data status row and keep the last completed health state visible during automatic polling.
- Move manual refresh activity to the Refresh button.
- Add `CURRENT`, `PARTIAL`, `DEGRADED`, `STALE`, and `OFFLINE` source-health classification with full diagnostic tooltips.
- Clarify held states as `G<n> ALERT HELD` while separately preserving the current Kp/G level.
- Add a Details window with current authority, 24-hour observed peak, warning, forecast maximum, current watch metadata, complete official message text, and NOAA three-day probabilities.
- Add parsing and diagnostics for NOAA's `3-day-geomag-forecast.txt` product.
- Add cumulative `Kp ≥4/5/6/7` probability presentation derived from NOAA's mutually exclusive daily categories.
- Reorganize settings into Alerts, NOAA Messages, and Behavior tabs.
- Move technical poll/stale controls under an Advanced expander and add Kp/G-labeled threshold selectors.
- Route test-output failures to explicit dialogs rather than overwriting Data status.
- Expand offline tests from 29 to 36.

## 0.1.3 — 2026-08-02

- Make current/completed three-hour Kp authoritative over a developing one-minute reset.
- Preserve all three Kp authorities visibly.
- Add storm-state hold from completed observations and active NOAA warnings.
- Correct NOAA thirds-based Kp class mapping and G-scale thresholds.

## 0.1.2 — 2026-08-02

- Repair forecast parsing for NOAA's current list-of-object JSON representation.
- Preserve compatibility with the earlier header-row matrix representation.

## 0.1.1 — 2026-08-02

- Add continuous Kp color mapping, source diagnostics, concurrent fetching, retries, and a three-hour fallback.

## 0.1.0 — 2026-08-02

- Initial GTK monitor with Kp, forecast maximum, official messages, thresholds, desktop notifications, speech, quiet hours, mute, persistence, installer, and offline tests.
