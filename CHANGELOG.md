# Changelog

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
