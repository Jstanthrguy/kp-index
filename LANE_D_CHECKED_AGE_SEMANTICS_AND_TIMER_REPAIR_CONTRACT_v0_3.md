# Lane D — Checked-Age Semantics and Timer Repair Contract v0.3

## 1. Purpose

This contract authorizes a bounded repair of the landing-page checked-age
presentation.

The observed defect is:

    CURRENT · checked 0s ago

The elapsed value remains frozen at zero while the application remains open.

This lane does not authorize implementation merely by creating this contract.
It does not authorize changes to NOAA authority, Kp selection, alerts,
notifications, polling cadence, appearance behavior, or Future Watch.

This v0.3 candidate supersedes the uncommitted v0.2 candidate solely to
complete inherited digest-lock authority. The uncommitted v0.2 candidate had
already superseded v0.1.

## 2. Accepted Git Authority

Repository:

    $HOME/path/to/kp_index

Branch:

    landing-page-refactor

Contract parent HEAD:

    b1ccfd47660213e73d2a15a8f6b88bcd01633f46

Version control remains local Git only.

No Git remote, GitHub publication, or remote push is authorized.

## 3. Confirmed Existing Behavior

The accepted source trace establishes this sequence:

1. `NoaaClient.fetch_snapshot()` assigns `fetched_at_utc` before starting the
   parallel NOAA source operations.
2. The refresh worker returns a completed snapshot to the GTK main thread.
3. `MonitorWindow._apply_snapshot()` accepts the snapshot.
4. `_render()` builds one immutable `LandingPageState`.
5. `classify_data_health()` calculates checked age from render time minus
   `snapshot.fetched_at_utc`.
6. `LandingPageView.render()` assigns the same resolved health text to the
   header and footer.
7. No presentation timer reconstructs that state between refreshes.
8. The existing repeating timer owns NOAA polling and initiates network
   refreshes.

The checked age is therefore normally resolved as zero during snapshot
application and remains frozen until the next render.

## 4. Adjudicated Meaning of Checked

“Checked” means:

> Elapsed time since the most recent refresh attempt completed and its resulting
> snapshot was accepted by the application on the GTK main thread.

The authoritative reset event is snapshot acceptance within
`MonitorWindow._apply_snapshot()`.

The completion timestamp must be application-owned and timezone-aware.

The recommended internal semantic name is:

    last_check_completed_at_utc

Equivalent naming is permitted only when the same meaning remains explicit.

## 5. Refresh Outcome Semantics

Checked age resets when an accepted refresh result is:

- current;
- partial;
- degraded;
- stale;
- offline;
- or an exception-derived error snapshot.

The health prefix communicates the result of the completed check.

Examples:

    CURRENT · checked 12s ago
    PARTIAL · 1 source unavailable · checked 12s ago
    OFFLINE · checked 12s ago

An offline or failed refresh still constitutes a completed check.

The application must not preserve the age of an older successful refresh after
a newer failed attempt has completed and been accepted.

## 6. Events That Must Not Reset Checked Age

Checked age must not reset because of:

- refresh initiation;
- Refresh button activation;
- worker-thread creation;
- a presentation timer tick;
- landing-page rendering;
- Settings Apply;
- appearance changes;
- mute-state changes;
- window resize;
- scrolling;
- source observation timestamps;
- forecast validity transitions;
- warning validity transitions.

During an active refresh, the prior accepted checked age continues advancing.

## 7. Timestamp Separation

`SpaceWeatherSnapshot.fetched_at_utc` must not be redefined or repurposed by
Lane D.

It currently represents snapshot acquisition-start context.

Lane D must maintain a separate application-owned refresh-completion timestamp.

Checked age must not be derived from:

- Kp observation time;
- three-hour interval start;
- three-hour interval end;
- NOAA message issue time;
- forecast valid time;
- page render time alone.

Source observation age and local checked age remain separate concepts.

## 8. Presentation Timer

A new lightweight GTK timer is authorized.

It must be:

- owned by `MonitorWindow`;
- separate from the NOAA polling timer;
- represented by a separate source identifier;
- scheduled at a nominal one-second cadence;
- free of network activity;
- free of worker-thread creation;
- free of alert-engine evaluation;
- free of notification or speech delivery;
- free of configuration or state-file writes;
- free of widget or signal-handler creation;
- protected against duplicate timer accumulation;
- explicitly removed during shutdown.

The recommended internal semantic name is:

    _status_timer_id

Equivalent naming is permitted only when ownership remains unambiguous.

Before the first accepted snapshot, the timer callback must be a harmless
no-op.

## 9. Presentation Reconstruction

The status timer callback must reconstruct presentation state from:

- the currently accepted snapshot;
- current configuration;
- the current timezone-aware clock time;
- the accepted refresh-completion timestamp;
- retained output-failure context, when present.

The existing immutable presentation architecture must remain intact.

The callback must use the accepted presentation-builder and view-render path.
It must not directly write operational Kp, alert, warning, forecast, hold, or
health semantics into GTK labels from `MonitorWindow`.

Full presentation reconstruction is authorized because existing presentation
fields include time-sensitive staleness and validity decisions.

Presentation-only reconstruction must not:

- fetch NOAA data;
- select a new source snapshot;
- mutate the accepted snapshot;
- evaluate alerts;
- deliver notifications or speech;
- save configuration;
- save application state.

## 10. Explicit Checked-Time Input

The presentation layer must receive checked-time authority explicitly.

It must not silently infer refresh-completion time from
`snapshot.fetched_at_utc`.

An immutable checked-age or refresh-status presentation value may be introduced
if that keeps the authority boundary clearer.

The presentation builder must remain deterministic for explicit inputs.

## 11. Output-Failure Preservation

A presentation-only timer must not silently erase output-failure state resolved
during the most recently accepted snapshot application.

Any output-failure collection needed by repeated rendering must remain available
until the next accepted snapshot replaces it.

Settings Apply must not clear checked-age or output-failure context.

## 12. Timer Lifecycle

The implementation must demonstrate:

1. one status timer per active monitor window;
2. repeated scheduling does not accumulate callbacks;
3. the timer stops when `_closing` becomes true;
4. its source identifier is cleared when its callback terminates;
5. `_prepare_shutdown()` removes the status timer;
6. title-bar close removes the timer;
7. Ctrl+Q removes the timer;
8. SIGINT and SIGTERM continue through the accepted shutdown path;
9. shutdown remains traceback-free.

The existing polling timer remains independently owned and unchanged in
purpose.

## 13. Human-Age Formatting

The existing bounded formatter remains authoritative:

- seconds below 60 seconds;
- whole minutes below 60 minutes;
- hours and minutes thereafter;
- negative values clamped to zero.

Representative transitions are:

    0s
    1s
    59s
    1m
    59m
    1h 0m
    1h 1m

Exact subsecond timing is not promised.

The displayed value must be monotonic between accepted refresh completions.

## 14. Authorized Implementation Path Set

The implementation may modify only:

    space_weather_monitor/app.py
    space_weather_monitor/landing_page.py
    space_weather_monitor/presentation.py
    tests/test_presentation.py
    tests/test_landing_page.py
    tests/test_landing_page_view_contract.py
    tests/test_appearance_settings.py
    tests/test_lifecycle_contract.py

The implementation may add this focused Lane D test module:

    tests/test_checked_age_contract.py

`tests/test_landing_page_view_contract.py` and
`tests/test_appearance_settings.py` both enforce inherited accepted digests for
`space_weather_monitor/landing_page.py` and `tests/test_landing_page.py`.

`tests/test_appearance_settings.py` additionally enforces the inherited accepted
digest for the complete `tests/test_landing_page_view_contract.py` file.

Modification of `tests/test_landing_page_view_contract.py` is authorized only to
add focused Lane D contract assertions within its existing runtime/view boundary
and to update the inherited expected digests after the final Lane D source and
focused-test bytes are settled and before final regression acceptance.

Modification of `tests/test_appearance_settings.py` is authorized only to update
the inherited expected digests for `space_weather_monitor/landing_page.py`,
`tests/test_landing_page.py`, and `tests/test_landing_page_view_contract.py`
after the final Lane D source and focused-test bytes are settled and before final
regression acceptance. Lane D must not otherwise alter Lane C appearance
assertions or behavior.

The digest-lock assertions must not be removed, bypassed, weakened, or replaced
with self-derived expected values.

No other path is authorized without separate review.

## 15. Protected Runtime Paths

The following runtime paths are not authorized for Lane D modification:

    space_weather_monitor/models.py
    space_weather_monitor/noaa_client.py
    space_weather_monitor/alert_engine.py
    space_weather_monitor/notifiers.py
    space_weather_monitor/config.py
    space_weather_monitor/appearance.py
    space_weather_monitor/main.py

`space_weather_monitor/landing_page_view.py` is also protected unless review
proves that the existing `render(LandingPageState)` interface cannot satisfy
this contract.

Direct label mutation from `MonitorWindow` is not an acceptable reason to
reopen the view path.

## 16. Protected Operational Behavior

Lane D must not change:

- NOAA endpoints;
- request concurrency;
- network timeout;
- polling cadence;
- manual-refresh behavior;
- current three-hour Kp authority;
- minute Kp qualification;
- completed-observation fallback;
- operational hold;
- Kp-to-G conversion;
- hero color authority;
- alert thresholds;
- alert re-arming;
- warning selection;
- forecast selection;
- watch selection;
- outlook selection;
- notification behavior;
- speech behavior;
- mute behavior;
- quiet hours;
- configuration persistence;
- appearance settings;
- title-bar close;
- Ctrl+Q;
- SIGINT;
- SIGTERM;
- installed launchers.

The operator’s personal drone no-fly threshold remains:

    Kp >= 4.0

Lane D does not integrate that threshold into application authority or
alerting.

## 17. Future Watch Boundary

Future Watch is a separate authority-sensitive lane.

Lane D must not redesign, expand, suppress, reorder, or reinterpret:

- NOAA watches;
- official messages;
- forecast maxima;
- outlooks;
- future validity windows;
- forecast confidence;
- drone-flight future advisories.

Any time-based presentation reconstruction must use the already accepted
precedence rules.

## 18. Required Focused Tests

Focused validation must include:

1. checked age uses explicit completion authority;
2. snapshot acquisition-start time is not treated as completion time;
3. age advances through second and minute boundaries;
4. age resets on an accepted initial refresh;
5. age resets on an accepted periodic refresh;
6. age resets on an accepted manual refresh;
7. age resets on an accepted partial result;
8. age resets on an accepted offline or error result;
9. age does not reset when refresh begins;
10. age does not reset during Settings Apply;
11. Settings Apply preserves the most recently accepted output-failure context;
12. timer ticks make no network request;
13. timer ticks perform no alert evaluation;
14. timer ticks perform no output delivery;
15. timer ticks perform no persistent write;
16. repeated scheduling creates no duplicate status timer;
17. shutdown removes the status timer;
18. header and footer remain synchronized;
19. the view remains free of timer and thread ownership;
20. immutable landing-page state remains preserved;
21. existing source-health classification remains preserved;
22. both inherited Lane A digest-lock modules identify the accepted final
    Lane D `landing_page.py` and `test_landing_page.py` bytes;
23. the Lane C appearance digest lock identifies the accepted final Lane D
    `test_landing_page_view_contract.py` bytes.

## 19. Regression and Smoke Acceptance

Required eventual acceptance includes:

    FOCUSED_LANE_D_TESTS=PASS
    FOCUSED_LANE_C_TESTS=PASS_42
    FOCUSED_LANE_B_TESTS=PASS_22
    FOCUSED_LANE_A_TESTS=PASS_27
    SETTINGS_CONTRACT_TESTS=PASS_6
    LIFECYCLE_CONTRACT_TESTS=PASS
    COMPLETE_REGRESSION=PASS
    SETTINGS_SMOKE=PASS
    SHUTDOWN_SMOKE=PASS
    TITLE_BAR_CLOSE=PASS
    CTRL_Q_CLOSE=PASS

The accepted regression count before Lane D is 139. The final count may
increase through authorized Lane D tests. Existing tests must not be removed
merely to preserve a numerical total.

Digest updates in `tests/test_landing_page_view_contract.py` and
`tests/test_appearance_settings.py` must be performed only after the final Lane D
source and test bytes are settled. Both modules must lock the same accepted
SHA-256 values for `space_weather_monitor/landing_page.py` and
`tests/test_landing_page.py`. `tests/test_appearance_settings.py` must also lock
the accepted final SHA-256 value for
`tests/test_landing_page_view_contract.py`.

Manual acceptance must show:

- checked age advances while the page remains open;
- checked age resets after an accepted refresh;
- manual Refresh resets only after completion;
- no network request occurs solely because checked age changes;
- no duplicate callbacks accumulate;
- title-bar and Ctrl+Q shutdown remain clean.

## 20. Codex Boundary

Codex implementation is not authorized by creation of this contract candidate.

After independent review and local commit of the accepted contract:

- use a fresh Codex session;
- launch with `codex --no-alt-screen`;
- use model `gpt-5.6-sol`;
- use reasoning level `high`;
- record `/status` before and after the task;
- leave implementation unstaged and uncommitted;
- do not access the network;
- do not modify the installed daily driver;
- do not create a rollback archive;
- do not stage or commit.

## 21. Contract State

    LANE_D_AUTHORITY_CONTRACT=v0.3
    CHECKED_AGE_SEMANTICS=ADJUDICATED
    SUPERSEDES_UNCOMMITTED_CONTRACT=v0.2
    IMPLEMENTATION_PATH_SET=BOUNDED
    PATCH_AUTHORIZED=false
    CODEX_IMPLEMENTATION_AUTHORIZED=false
    CONTRACT_REPAIR=COMPLETE_DIGEST_LOCK_AUTHORITY
    NEXT_ACTION=INDEPENDENT_CONTRACT_REVIEW
