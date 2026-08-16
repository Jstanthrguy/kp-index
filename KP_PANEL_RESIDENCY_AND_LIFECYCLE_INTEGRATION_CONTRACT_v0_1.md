# Kp Index Panel Residency and Lifecycle Integration Contract v0.1

## 1. Contract identity

- **CONTRACT_CLASS:** `BOUNDED_IMPLEMENTATION_CONTRACT`
- **SOURCE_STATE:** `VERIFIED_KP_V0_1_7`
- **TARGET_LANE:** `PANEL_RESIDENCY_AND_LIFECYCLE_INTEGRATION`
- **BASELINE_BRANCH:** `landing-page-refactor`
- **BASELINE_HEAD:** `4553143ff85fd68e31ba52415f7de0e5f25aa717`
- **BASELINE_TREE:** `34940dc7856f3a15cddcb460be1d8322420e7315`
- **BASELINE_TECHNICAL_VERSION:** `v0.1.7`
- **IMPLEMENTATION_AUTHORIZED_BY_THIS_DOCUMENT:** `false`
- **VERSION_ASSIGNMENT_FOR_RESULT:** `DEFERRED_UNTIL_VERIFIED_CLOSEOUT`

This contract defines the bounded implementation target. It does not itself authorize repository implementation, commit, promotion, installation, deployment, or mutation of the operator's live XFCE configuration.

## 2. Authority and excluded prior artifact

The authoritative implementation baseline is commit:

`4553143ff85fd68e31ba52415f7de0e5f25aa717`
(`Implement Lane D checked-age timer repair`)

The preexisting untracked file:

`KPA_OUTPUT_ISOLATION_AND_ALERT_BACKLOG_REPAIR_CONTRACT_v0_1.md`

is outside this lane, is non-authoritative for this work, and must not be edited, deleted, interpreted as implementation authority, or incorporated into Panel Residency semantics.

## 3. Verified preimage findings

Read-only source audit established:

1. `MonitorWindow` is the existing runtime owner for:
   - NOAA acquisition,
   - periodic polling,
   - manual refresh,
   - accepted refresh completion,
   - `last_check_completed_at_utc`,
   - the one-second checked-age/status timer,
   - `AlertEngine`,
   - `Notifier`,
   - speech,
   - desktop notifications,
   - persistent state,
   - and the main GTK presentation.

2. `SpaceWeatherApplication` is the GTK application lifecycle owner.

3. Lane D established a protected checked-age authority:
   - `last_check_completed_at_utc` is assigned only upon accepted `_apply_snapshot()` completion.
   - the one-second status timer advances presentation age without creating acquisition authority.

4. Current window-close behavior is terminal:
   - `delete-event` invokes shutdown,
   - shutdown removes acquisition and status sources,
   - destruction leads to application quit.

5. Existing configuration includes `launch_minimized`, but no panel-residency or XDG autostart implementation exists.

6. No existing panel/tray implementation exists in the repository.

## 4. Verified T580 panel transport proof

The target host is XFCE 4.18 with an existing XFCE `systray`.

The Ayatana AppIndicator library is installed but its probe produced no visible panel item because the required panel host is not active. Ayatana is therefore not the selected implementation transport for this lane.

A transient `Gtk.StatusIcon` probe through the already-running XFCE systray demonstrated all required transport behaviors:

- numeric badge visible in panel: **PASS**
- direct single-left-click activation: **PASS**
- closing the temporary window while the badge remains resident: **PASS**
- right-click context menu: **PASS**

No XFCE configuration change and no additional package were required.

`Gtk.StatusIcon` is deprecated API. That is accepted as known compatibility debt for the verified GTK3/XFCE target only if all StatusIcon-specific behavior is isolated behind a narrow panel adapter boundary.

## 5. Primary objective

Make Kp Index behave as a panel-resident instrument while retaining one existing application runtime.

The implementation must provide:

- persistent compact Kp presentation in the existing XFCE systray;
- direct left-click restoration of the existing Kp Index GUI;
- hide/collapse behavior when the GUI is minimized or closed;
- continued acquisition, notifications, speech, alerts, and checked-age processing while the main GUI is hidden;
- runtime Pause / Resume;
- panel `Check Now`;
- explicit terminal Quit;
- optional login autostart;
- optional start-hidden-in-panel behavior.

This is a lifecycle and presentation integration lane, not a Kp acquisition redesign.

## 6. Single-runtime invariant

There must be exactly one Kp runtime authority.

The implementation must not create a second:

- `NoaaClient`,
- polling loop,
- periodic acquisition timer,
- acquisition thread owner,
- accepted-check timestamp,
- checked-age timer,
- `AlertEngine`,
- `Notifier`,
- speech path,
- notification path,
- snapshot authority,
- Kp-selection implementation,
- or background daemon/service.

The panel must consume state already owned or rendered by `MonitorWindow`.

The panel adapter must contain no NOAA fetching and no independent Kp interpretation.

## 7. Panel presentation semantics

### 7.1 Normal panel state

The panel should display a compact numeric representation of the current operational Kp, suitable for the existing approximately 22-pixel XFCE systray.

Example:

`3.3`

The exact decimal formatting may follow the existing operational Kp presentation, but the panel must not introduce a different Kp-selection or rounding authority.

Before any accepted snapshot exists, the indicator must show an unmistakable no-data state rather than inventing a Kp value.

### 7.2 Tooltip

The tooltip should provide richer state using existing presentation truth, such as:

`Kp Index — Kp 3.33`
`CURRENT · checked 37s ago`

The panel should reuse existing presentation/data-health state where practical rather than independently reconstructing CURRENT/STALE/OFFLINE semantics.

### 7.3 Efficient updates

The one-second checked-age presentation may update the tooltip while hidden.

The implementation must not regenerate or replace the numeric badge image every second when its visible Kp value has not changed.

Panel updates must remain presentation work only and must not increase NOAA polling frequency.

## 8. Panel interaction contract

### Left click

A single left click on the panel item must:

1. show the existing `MonitorWindow` if hidden;
2. restore it if iconified;
3. present/focus that same existing window.

It must not create a second `MonitorWindow`.

### Right click

The panel context menu must expose, at minimum:

- `Open Kp Index`
- `Pause Monitoring` or `Resume Monitoring`
- `Check Now`
- separator
- `Quit Kp Index`

The menu may expose current state text if useful, but must not add unrelated functions in this lane.

## 9. Window lifecycle contract

### Close X

When panel residency is operational:

`Close X -> hide existing main window -> continue runtime`

Closing the window must not:

- set `_closing`,
- call `_prepare_shutdown()`,
- destroy the runtime window,
- remove polling timers,
- remove the checked-age timer,
- stop speech,
- stop notifications,
- or quit the GTK application.

### Minimize

Minimizing the main GUI must collapse/hide it to the panel rather than leaving a normal minimized task-list window.

### Explicit Quit

Explicit Quit remains terminal.

The existing true shutdown path must remain authoritative for:

- panel `Quit Kp Index`,
- application `app.quit`,
- `Ctrl+Q`,
- SIGINT,
- SIGTERM,
- shutdown smoke testing,
- and any other existing explicit quit authority.

True shutdown must continue to remove acquisition/status sources and save state.

### Safe fallback

If panel initialization fails or a usable panel item cannot be established:

- the application must not hide itself into an inaccessible background process;
- start-hidden-in-panel must fall back to showing the normal GUI;
- window close must not strand the process without a restoration path.

No silent invisible-runtime state is permitted.

## 10. Pause / Resume semantics

Pause is distinct from shutdown and must have its own runtime state.

A suitable implementation may use a field such as:

`_monitoring_paused`

but exact internal naming is implementation detail.

### Pause

Pause must:

- stop/cancel future automatic acquisition scheduling;
- cancel a not-yet-run initial automatic refresh callback if applicable;
- leave the application alive;
- leave the panel alive;
- leave the main GUI available;
- leave the one-second checked-age/status timer active;
- preserve the current snapshot;
- preserve `last_check_completed_at_utc`;
- preserve retained output failures;
- preserve alert/notifier state;
- allow `Check Now`.

Pause must not call `_prepare_shutdown()` or set `_closing`.

### In-flight request at pause time

If an acquisition thread is already in flight when Pause is selected:

- it is not forcibly killed;
- its result may complete and be accepted under the normal acceptance path;
- Pause prevents subsequent automatic acquisitions.

### Checked age while paused

Checked age must continue advancing from the last accepted completion time.

Pause must not freeze, reset, rewrite, or fabricate `last_check_completed_at_utc`.

### Check Now while paused

`Check Now` must perform one manual refresh while preserving the paused state.

Successful acceptance updates checked age normally through `_apply_snapshot()`.

It must not implicitly Resume automatic polling.

### Resume

Resume must:

- leave all existing state intact;
- re-establish one periodic acquisition schedule without duplication;
- request an immediate refresh unless an acquisition is already in progress;
- return the panel/menu to Running state.

### Persistence

Pause is runtime-only.

A newly launched Kp Index process begins in Running state unless a future independently authorized feature changes that rule.

A prior Pause must not silently survive logout/reboot/application restart.

## 11. Alert, notification, and speech preservation

Hiding the GUI must not alter:

- notification enablement,
- notification thresholds,
- speech enablement,
- speech thresholds,
- official NOAA message behavior,
- quiet hours,
- re-arm behavior,
- repeat behavior,
- retained alert identity/state,
- or output failure retention.

Panel residency is not a new alert channel.

No panel-specific speech or notification event generation is authorized.

## 12. Protected Lane D checked-age semantics

The implementation must preserve the Lane D invariant that accepted refresh completion is the sole authority for:

`last_check_completed_at_utc`

In particular:

- panel open must not reset checked age;
- panel hide must not reset checked age;
- minimize must not reset checked age;
- Pause must not reset checked age;
- Resume itself must not reset checked age;
- settings Apply must not reset checked age;
- panel redraw must not reset checked age;
- tooltip update must not reset checked age;
- failed/rejected refresh results must continue to obey existing acceptance rules.

The existing checked-age contract suite must remain passing and be extended where necessary for panel/pause behavior.

## 13. Startup settings

The Behavior/Startup settings must expose two independent operator choices:

- `Start Kp Index automatically when I log in`
- `Start hidden in panel`

They must not be conflated.

Valid combinations include:

- autostart off + normal manual launch;
- autostart off + manual launch initially hidden;
- autostart on + GUI visible after login;
- autostart on + hidden panel-resident startup.

## 14. `launch_minimized` migration

The existing operator-facing `Launch minimized` behavior is superseded by panel residency.

The canonical new semantic should be represented by a clearly named setting such as:

`start_hidden_in_panel`

The implementation must preserve backward compatibility with an existing configuration containing:

`launch_minimized=true`

when no explicit new setting has yet been stored.

A legacy true value should migrate or resolve to start-hidden-in-panel rather than silently losing the operator's prior startup preference.

After migration, the UI should use the new permanent terminology.

The implementation must not retain two independently effective settings that can contradict each other.

## 15. XDG autostart contract

Login autostart must use a user-level XDG autostart entry.

It must not:

- require root,
- modify `/etc`,
- modify `/usr`,
- modify the XFCE panel configuration,
- create a systemd service,
- create a daemon,
- or require installation of another package.

The managed entry should reside under the effective user XDG configuration home, normally equivalent to:

`~/.config/autostart/`

### Managed ownership

The Kp Index autostart helper must distinguish its own managed entry from an unrelated/preexisting operator file.

A managed marker or equivalently strong ownership test is required.

The implementation must not blindly overwrite or delete an existing conflicting autostart file it cannot establish as its own.

Such a conflict must produce an explicit settings error.

### Launcher resolution

The autostart `Exec` target must use a stable installed/operational Kp Index launcher.

The candidate repository path must not be hardcoded into the generated autostart entry.

If no stable launcher can be resolved, enabling autostart must fail visibly rather than create a broken login entry.

Shell injection or unsafe string interpolation is prohibited.

### Configuration consistency

The saved autostart preference and managed XDG entry must not silently diverge.

If enable/disable synchronization fails, Settings Apply/Save must report the failure and must not falsely report a successful final state.

### Test isolation

Automated tests and settings smoke tests must use temporary XDG roots.

They must not create, edit, or remove the operator's real:

`~/.config/autostart/`

entry.

Creation of the actual live login-autostart entry is deferred until separately authorized operator smoke testing.

## 16. Panel adapter boundary

StatusIcon-specific logic should be isolated in a narrow module rather than embedded throughout application business logic.

Preferred new module:

`space_weather_monitor/panel.py`

or an equivalently clear permanent name established before implementation.

That adapter may own:

- `Gtk.StatusIcon`,
- in-memory numeric badge rendering,
- tooltip synchronization,
- left-click signal adaptation,
- right-click menu presentation,
- panel visibility,
- menu-label updates,
- deprecation-local transport details.

It must not own:

- NOAA access,
- timers for NOAA acquisition,
- `AlertEngine`,
- `Notifier`,
- checked-age calculation authority,
- Kp selection,
- state persistence,
- or application shutdown policy.

## 17. Autostart helper boundary

XDG autostart file management should be isolated from `MonitorWindow` presentation logic.

Preferred new module:

`space_weather_monitor/autostart.py`

or an equivalently clear permanent name established before implementation.

The helper may own:

- XDG autostart path resolution,
- managed-file detection,
- safe create/update/remove operations,
- launcher resolution/validation,
- testable desktop-entry rendering.

It must not own application runtime state or monitoring semantics.

## 18. Authorized implementation writable boundary

After separate operator authorization, implementation is bounded to the smallest necessary subset of:

- `space_weather_monitor/app.py`
- `space_weather_monitor/config.py`
- new `space_weather_monitor/panel.py`
- new `space_weather_monitor/autostart.py`
- `tests/test_lifecycle_contract.py`
- `tests/test_checked_age_contract.py`
- `tests/test_settings_contract.py`
- new panel-specific contract/unit test file(s)
- new autostart-specific contract/unit test file(s)

If implementation evidence demonstrates that another tracked source file is genuinely required, work must stop and the writable boundary must be re-adjudicated before modifying it.

No README/documentation change is required for implementation correctness in this lane unless separately authorized.

## 19. Explicitly protected / forbidden areas

This lane does not authorize semantic changes to:

- `space_weather_monitor/noaa_client.py`
- `space_weather_monitor/alert_engine.py`
- `space_weather_monitor/notifiers.py`
- Kp source selection,
- NOAA endpoint behavior,
- forecast interpretation,
- official alert interpretation,
- Kp/G-scale mapping,
- existing alert thresholds,
- existing notification thresholds,
- existing speech thresholds,
- observation staleness rules,
- data-health meaning,
- Lane D checked-age acceptance semantics,
- appearance palette semantics,
- quiet-hour semantics.

No new remote, network service, IPC daemon, socket server, database, telemetry, cloud service, or external account is authorized.

## 20. Required automated validation

The implementation validation must prove at minimum:

1. Existing full test suite remains passing.

2. Panel adapter:
   - creates at most one StatusIcon;
   - owns no network polling;
   - owns no NOAA client;
   - owns no alert/notifier authority;
   - direct activation targets the existing window;
   - right-click menu exposes required actions;
   - repeated state updates do not create duplicate panel objects.

3. Close-to-panel:
   - does not set `_closing`;
   - does not remove polling timer;
   - does not remove status timer;
   - does not destroy the runtime window;
   - does not call application quit.

4. Explicit Quit:
   - still executes true shutdown;
   - removes initial/poll/status sources;
   - preserves existing shutdown smoke behavior.

5. Pause:
   - cancels future automatic acquisition;
   - does not cancel checked-age presentation;
   - preserves timestamp and snapshot;
   - allows manual Check Now;
   - does not Resume because of manual Check Now;
   - does not create duplicate periodic timers.

6. Resume:
   - performs or requests one immediate refresh where appropriate;
   - restores exactly one periodic timer.

7. In-flight acquisition:
   - may complete after Pause;
   - accepted completion continues through the normal `_apply_snapshot()` authority.

8. Checked-age invariants:
   - only accepted `_apply_snapshot()` completion assigns the completion timestamp;
   - panel/lifecycle actions do not assign it.

9. Hidden runtime:
   - alert engine remains active for accepted automatic results;
   - notifier/speech paths remain unchanged.

10. Settings:
    - startup controls round-trip;
    - legacy `launch_minimized` preference migrates deterministically;
    - applying unrelated settings preserves checked age and output failures.

11. Autostart:
    - tests operate only in temporary XDG roots;
    - managed entry creation is deterministic;
    - disable removes only the managed entry;
    - conflicting foreign file is not overwritten/deleted;
    - unresolved launcher fails explicitly;
    - no actual operator autostart file is touched by automated tests.

## 21. Required host smoke validation

After automated validation passes, and only when separately authorized, T580 smoke testing must demonstrate:

- one visible numeric panel badge;
- no duplicate badge after repeated GUI open/hide cycles;
- left click opens the existing GUI;
- Close X collapses to panel;
- minimize collapses to panel;
- monitoring continues while hidden;
- checked age continues advancing while hidden;
- notifications/speech remain operational while hidden;
- Pause stops automatic refresh;
- checked age keeps advancing during Pause;
- Check Now works while Paused without resuming;
- Resume restarts automatic refresh;
- right-click menu functions;
- explicit Quit removes panel item and terminates cleanly;
- shutdown smoke remains PASS;
- settings smoke remains PASS;
- no meaningful idle-load regression is observed.

Autostart live testing is a distinct host mutation and requires explicit operator authorization before the real user XDG autostart entry is created.

## 22. Acceptance boundary

The lane is not complete merely because a panel badge appears.

Acceptance requires preservation of the existing runtime authorities and successful proof of:

- single runtime;
- single acquisition authority;
- single checked-age authority;
- close/minimize-to-panel behavior;
- direct restore;
- Pause/Resume correctness;
- manual Check Now while Paused;
- hidden alert/speech continuity;
- explicit clean Quit;
- safe fallback if panel integration is unavailable;
- isolated XDG autostart behavior;
- and regression-free existing tests.

## 23. Commit and promotion

No commit is authorized by this contract alone.

No version increment is assigned by this contract alone.

No deployment or daily-driver promotion is authorized by this contract alone.

Implementation, commit, technical-version assignment, and promotion each remain gated by subsequent operator review and acceptance.
