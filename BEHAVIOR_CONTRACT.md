# Space Weather Monitor 0.2.2 — Behavior Contract

## Authority boundaries

- NOAA's current three-hour `estimated` or `observed` forecast point is the primary operational Kp authority.
- NOAA's latest completed three-hour observed product remains primary when no current three-hour point is available.
- The one-minute estimated Kp is a developing trend. It is displayed separately and cannot independently downgrade, trigger, or re-arm an authoritative storm state.
- NOAA's alerts feed is the authority for official alerts, warnings, watches, and sudden-impulse messages.
- NOAA's three-day geomagnetic forecast text is the authority for daily Active, Minor, Moderate, and Strong–Extreme probabilities.
- Cumulative threshold probabilities are arithmetic sums of those mutually exclusive NOAA categories and are labeled as such.
- The application does not convert a local threshold crossing into an official NOAA message.

## Primary and held state

- The raw primary Kp remains visible and is never replaced by a held alert class.
- A completed storm observation may hold the alert state through the following three-hour interval.
- An active NOAA Kp warning may hold the alert state until its published expiration.
- When the held class exceeds the current class, the status reads `G<n> ALERT HELD` and the secondary line reports the current Kp/G level.
- A hold blocks false re-arming but does not create duplicate threshold notifications.

## Data health and refresh behavior

- `CURRENT`: authoritative Kp is fresh and all configured NOAA sources returned valid data.
- `PARTIAL`: authoritative Kp is fresh, but one or more supporting NOAA products failed.
- `DEGRADED`: only provisional Kp is available, a source restriction is active, or an output failed.
- `STALE`: the selected Kp authority exceeds its source-specific stale interval.
- `OFFLINE`: no usable Kp authority is available.
- Refresh activity is not a data-health state.
- Automatic polling does not alter the Data status row while a request is in flight.
- A manual refresh changes only the Refresh button to `Refreshing…`; the last completed source-health state remains visible.
- The completed result is applied to the display as one UI update.

## Details and probability presentation

- The compact main window remains the operational summary.
- The Details window may show the highest observed three-hour Kp from the preceding 24 hours, active warning, 24-hour forecast maximum, current watch window, complete latest official message, and three-day probability table.
- NOAA daily categories are displayed both directly in documentation and cumulatively in the Details table:
  - `Kp ≥4` = Active + Minor + Moderate + Strong–Extreme
  - `Kp ≥5` = Minor + Moderate + Strong–Extreme
  - `Kp ≥6` = Moderate + Strong–Extreme
  - `Kp ≥7` = Strong–Extreme
- The application does not invent CME arrival times or claim GPS disruption from Kp alone.

## Color behavior

- The numeric Kp value uses a continuous, clamped Kp 0–9 color scale designed for the dark window.
- Kp 5 aligns with yellow; increasing values progress through orange, red, magenta, and violet.
- Color is supplementary. Numeric Kp, G-scale text, authority, interval, and status remain explicit.

## Alert behavior

- Visual, desktop-notification, and speech thresholds are independent.
- Threshold comparison uses the conventional Kp class: 4.67 is Kp class 5 and 5.67 is Kp class 6.
- Each threshold triggers on entry into its active state.
- A threshold re-arms only after authoritative Kp remains below it for the configured period and no alert hold applies.
- Existing NOAA messages are baselined on first launch to prevent a historical-message flood.
- New official messages are deduplicated by product ID and issue timestamp.
- Muting suppresses notification, speech, and optional sound while monitoring continues.
- Quiet hours can suppress desktop notifications and speech independently.

## Historical presentation

- The independent history viewer reads a journal snapshot without modifying records or operational state. Reopening the viewer reads the latest persisted journal.
- The 48-hour view remains the default. Named intervals initially use the present UTC endpoint, and navigation preserves adjacent interval boundaries. The 27-day preset is exactly 648 hours; it does not imply an exact solar rotation period.
- Render factual values and authority revisions with density-sensitive markers, UTC divisions and a standard Kp 0–9 scale (expanded for anomalous stored values rather than clipping them). Missing three-hour periods remain disconnected.
- The table follows the selected interval and initially sorts newest observations first, with journal index resolving equal timestamps. Column sorting is presentation-only; All exposes every accepted record and record selection preserves provenance.
- No new acquisition, interpolation, averaging, alert behavior, predictive analysis or archival policy is introduced.

## Settings organization

- Routine threshold and output choices are on the Alerts tab.
- Official NOAA message types are on the NOAA Messages tab.
- Window and quiet-hour controls are on the Behavior tab.
- Poll, timeout, and stale-source intervals are advanced controls and remain collapsed by default.
- Every visible setting remains editable regardless of whether its related output or quiet-hours feature is currently enabled.
- Disabled features retain their configured values and use them when later enabled.
- Apply saves and activates changes while keeping the dialog open; Save saves and closes; invalid values remain in the dialog with a visible error.
- The settings smoke test must use isolated XDG directories and must not touch the operator's real configuration or state.

## Failure and diagnostic behavior

- Failure of a supporting source does not invalidate a fresh operational Kp.
- Forecast-source failure remains distinct from a valid forecast with no future points.
- Malformed records are skipped; a feed is rejected if no valid primary records remain.
- Network requests use TLS validation, finite timeouts, bounded retries, and response-size limits.
- The Data status tooltip contains complete source and output errors.
- `space-weather-monitor --diagnose` checks DNS and each NOAA product without starting GTK.

## Lifecycle and shutdown behavior

- The initial GTK idle refresh is one-shot and returns `False`; it cannot become a permanent idle loop.
- Periodic polling uses a separate timeout callback and the configured polling interval.
- With start-hidden enabled, startup checks actual panel usability every 250 ms for up to 15 seconds using a monotonic deadline. A usable panel keeps the main window hidden; expiry without a usable panel opens the window. Acquisition remains independent of panel readiness. Explicit visible startup does not wait for the panel.
- Title-bar close hides the resident window when the panel is usable; explicit quit, `Ctrl+Q`, `SIGINT`, and `SIGTERM` converge on one shutdown path.
- Startup requires exclusive canonical state-path ownership and a qualified journal. Maintenance commands classify, explicitly initialize or migrate state, or explicitly abandon unresolved notification exposure without starting monitoring. Migration requires the legacy writer to be stopped.
- Shutdown stops new admission, removes refresh and status timers, cancels owned audio and gives qualified popup retirement priority within the single five-second budget. Remaining transport retirement and callback drain precede widget teardown and explicit quit. Unconfirmed retirement or uncommitted state cannot be reported as successful shutdown.
- A network worker already in progress is daemonized and may finish its bounded request, but its result is discarded after shutdown begins.
- Explicit quit must return the launcher process to the shell without `pkill`; a title-bar close that hides the resident window is not a quit.
- Both smoke modes isolate XDG configuration, data and state, disable NOAA refresh and manual outputs, and exercise graphical lifecycle without production state. `--shutdown-smoke-test` emits a terminal PASS marker only from GTK application shutdown after qualified output retirement.
