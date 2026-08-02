# Kp Index Landing-Page Refactor

## Lane B GTK Card Integration Contract v0.1

## Status and authority

    LANE_B_CONTRACT_STATUS=AUTHORITATIVE
    BASELINE_VERSION=0.1.6
    REQUIRED_BRANCH=landing-page-refactor
    REQUIRED_STARTING_HEAD=55a4c185631f67a7bcc505c726823b92662a8f77
    VERSION_CONTROL=LOCAL_GIT_ONLY
    GIT_REMOTE_CONFIGURED=false
    INSTALLED_DAILY_DRIVER_PROTECTED=true
    LANE_A_PRESENTATION_MODEL_ACCEPTED=true
    LANE_B_APPEARANCE_SETTINGS_AUTHORIZED=false
    LANE_B_CANDIDATE_INSTALLATION_AUTHORIZED=false

This contract governs the first GTK integration of the accepted deterministic
landing-page presentation model.

It does not authorize installation, daily-driver promotion, configurable
appearance controls, or modification of the accepted data-authority model.

## Repository authority

Repository root:

    $HOME/path/to/kp_index

Protected installed application:

    $HOME/.local/share/space-weather-monitor

Protected command launcher:

    $HOME/.local/bin/space-weather-monitor

Protected desktop launcher:

    $HOME/.local/share/applications/space-weather-monitor.desktop

All Git commits remain local. No Git remote, GitHub publication, push, pull,
fetch, or hosted repository authority is permitted.

## Governing documents

Lane B implementation must read and obey:

- `AGENTS.md`
- `docs/landing_page/PHASE1_READ_ONLY_ARCHITECTURE_AUDIT.md`
- `docs/landing_page/LANDING_PAGE_PRESENTATION_CONTRACT_v0_1.md`
- this Lane B integration contract
- `BEHAVIOR_CONTRACT.md`

The accepted Lane A implementation is also authority:

- `space_weather_monitor/landing_page.py`
- `tests/test_landing_page.py`

If implementation reveals a conflict among these authorities, work must stop
before changing files.

## Objective

Integrate the accepted `LandingPageState` into the GTK main window and replace
the existing flat, non-resizable information layout with a clear card-based
landing page.

The completed page must make these facts immediately distinguishable:

1. the primary operational Kp;
2. the NOAA G-scale classification for that same Kp;
3. a stronger retained operational hold, when present;
4. developing one-minute trend context;
5. latest completed three-hour observation;
6. strongest active NOAA warning;
7. next-24-hour forecast maximum;
8. current or upcoming watch;
9. latest official geomagnetic message;
10. data-health state.

Lane B is presentation integration only.

## Authorized path set

The intended changed-file set is exactly:

- `space_weather_monitor/app.py`
- `space_weather_monitor/landing_page_view.py`
- `tests/test_landing_page_view_contract.py`

Path roles:

### `space_weather_monitor/app.py`

Modify only as required to:

- construct the new GTK landing-page view;
- connect its existing operational controls to existing callbacks;
- build `LandingPageState` during rendering;
- pass an explicit local timezone;
- delegate presentation mutation to the view;
- make the main window resizable;
- preserve existing application and lifecycle ownership.

### `space_weather_monitor/landing_page_view.py`

Create a GTK-specific view module that:

- constructs the landing-page widget hierarchy;
- renders a completed `LandingPageState`;
- applies the fixed Lane B visual treatment;
- owns no data retrieval or source authority;
- performs no persistence, alerting, notification, speech, threading, or timer
  work.

### `tests/test_landing_page_view_contract.py`

Create focused tests that verify:

- the path and delegation boundary;
- explicit use of the Lane A builder;
- explicit local-timezone delivery;
- absence of data-authority logic in the view;
- preservation of lifecycle ownership;
- card and scrolling structure;
- fixed visual-treatment boundaries;
- installed-path and Git-independent behavior.

No other path is authorized.

If another path appears necessary, implementation must stop before changing it
and report:

- the additional path;
- why it is necessary;
- why the three-path boundary is insufficient;
- the smallest proposed expansion.

## Protected accepted paths

Lane B must not modify:

- `AGENTS.md`
- `BEHAVIOR_CONTRACT.md`
- `README.md`
- `CHANGELOG.md`
- `SHA256SUMS`
- `install.sh`
- `uninstall.sh`
- `run-tests.sh`
- `docs/landing_page/PHASE1_READ_ONLY_ARCHITECTURE_AUDIT.md`
- `docs/landing_page/LANDING_PAGE_PRESENTATION_CONTRACT_v0_1.md`
- `docs/landing_page/LANE_B_GTK_CARD_INTEGRATION_CONTRACT_v0_1.md`
- `space_weather_monitor/landing_page.py`
- `tests/test_landing_page.py`
- `space_weather_monitor/models.py`
- `space_weather_monitor/noaa_client.py`
- `space_weather_monitor/presentation.py`
- `space_weather_monitor/util.py`
- `space_weather_monitor/config.py`
- `space_weather_monitor/alert_engine.py`
- `space_weather_monitor/notifiers.py`
- `space_weather_monitor/main.py`
- `space_weather_monitor/diagnostics.py`
- existing tests and fixtures.

A required change to the Lane A model or its tests must be treated as a possible
Lane A defect and returned for independent adjudication rather than repaired
inside Lane B.

## Accepted data authority

Lane B must consume the resolved `LandingPageState`.

Neither `app.py` integration code nor `landing_page_view.py` may independently:

- select a primary Kp;
- choose among minute, observed, warning, hold, or forecast data;
- compute the strongest warning;
- compute the forecast maximum;
- classify source health;
- calculate outlook probabilities;
- map a separate G scale;
- derive an alternative Kp class;
- replace the hero value with a retained hold.

The view may derive non-semantic visual variations from already-resolved visual
fields, such as darkened variants of `hero.primary_color`.

It may not derive a competing severity authority.

## Required runtime integration

The main window must use the accepted public builder:

    build_landing_page_state(
        snapshot,
        config,
        *,
        now,
        local_tz,
        output_failures,
    )

The runtime integration must:

1. obtain one timezone-aware render time;
2. derive the system-local timezone from that same instant;
3. pass both values explicitly to the builder;
4. pass the existing output-failure collection;
5. render the returned state through the GTK view.

The intended semantics are equivalent to:

    render_now = utc_now()
    local_tz = render_now.astimezone().tzinfo

    page_state = build_landing_page_state(
        snapshot,
        self.config,
        now=render_now,
        local_tz=local_tz,
        output_failures=output_failures,
    )

Equivalent code is permitted.

The integration must not omit `local_tz`.

It must not allow UTC inherited from `render_now` to become the default visible
timezone on the T580.

## Local-timezone invariant

All landing-page times intended for operator display must use the system-local
timezone supplied to the Lane A builder.

The NOAA outlook dates remain UTC dates under the accepted model.

Lane B must not:

- reformat resolved timestamps independently in GTK;
- call the wall clock separately for each card;
- mix UTC and local display strings without explicit labeling;
- derive local time by stripping timezone information.

## View architecture

Create one GTK presentation component conceptually equivalent to:

    LandingPageView
      root
      scrollable_content
      header
      hero_card
      decision_context_card
      official_context_card
      health_footer
      controls
      render(state, ...)
      set_refresh_in_progress(...)
      set_muted(...)

Exact public names may differ when justified by clarity.

The view may expose existing control widgets or narrow signal-connection methods
so `MonitorWindow` can preserve callback ownership.

The view must not call application callbacks on its own except through GTK
signals connected by `MonitorWindow`.

## Main-window ownership

`MonitorWindow` retains ownership of:

- NOAA client construction;
- refresh initiation;
- background worker creation;
- snapshot receipt;
- alert-engine evaluation;
- notification delivery;
- speech delivery;
- application-state persistence;
- configuration persistence;
- settings dialog creation;
- details dialog creation;
- mute behavior;
- test-notification behavior;
- shutdown preparation;
- final application quit.

The GTK view owns only widget construction and presentation mutation.

## Lifecycle protection

Lane B must preserve the accepted lifecycle contract.

The following behavior must remain materially unchanged:

- one-shot initial idle refresh;
- dedicated periodic timer callback;
- existing refresh worker ownership;
- no result application after shutdown begins;
- existing title-bar close path;
- existing Ctrl+Q path;
- existing SIGINT path;
- existing SIGTERM path;
- removal of refresh sources during shutdown;
- best-effort state save;
- explicit GTK application quit.

Lane B must not move lifecycle authority into `landing_page_view.py`.

## Snapshot and alert-processing order

The existing snapshot-processing and alert-delivery sequence must remain
unchanged.

Presentation integration must not:

- render an independently fetched snapshot;
- trigger a second refresh;
- evaluate alerts from presentation state;
- notify from the GTK view;
- reorder alert evaluation merely to simplify rendering;
- suppress rendering when output delivery fails.

A valid snapshot must still render when notification or speech output reports a
failure. Those failures must be passed into the accepted data-health
classification.

## Main-window geometry

The redesigned main window must be resizable.

Required behavior:

    RESIZABLE=true
    MAIN_CONTENT_SCROLLABLE=true
    OPERATIONAL_CONTROLS_REMAIN_ACCESSIBLE=true

Recommended initial geometry:

    DEFAULT_WIDTH=600 to 680 pixels
    DEFAULT_HEIGHT=660 to 760 pixels
    MINIMUM_WIDTH=500 pixels or less
    MINIMUM_HEIGHT=540 pixels or less

Exact dimensions may be adjusted during implementation for GTK behavior and the
T580 display, but the window must no longer be fixed at 520 by 400 pixels.

The page must remain usable when reduced toward the minimum size.

## Widget hierarchy

The required page hierarchy is:

### Header

Display:

- application identity: `Kp Index`;
- compact data-health or last-check context;
- no competing primary Kp value.

### Hero card

Display:

- primary authority label;
- large formatted hero Kp value;
- G-scale classification for that same value;
- primary interval or timestamp;
- provisional or stale qualification when applicable;
- distinct operational-hold badge when a hold exists.

The hero card must remain legible when the hero is unavailable.

### Operational-hold badge

When a hold exists, display:

- held Kp class or corresponding G scale;
- explicit held-state wording;
- hold reason or a directly visible concise form of the reason.

The badge must remain visually and semantically separate from the hero number.

A stronger hold must not change:

- hero value;
- hero Kp class;
- hero G-scale text;
- hero interval;
- hero gradient authority.

### Decision-context card

Display four independently labeled summaries:

- developing one-minute estimate;
- latest completed observation;
- active NOAA warning;
- 24-hour forecast maximum.

Unavailable values must remain explicitly unavailable rather than disappearing
without explanation.

The layout may use a two-column grid when space permits and a one-column
arrangement when necessary for readability.

### Official-context card

Presentation precedence:

1. current or upcoming watch, when available;
2. otherwise latest official geomagnetic message;
3. otherwise an explicit no-current-message state.

When a watch is displayed, it must remain clearly identified as future context.

The active-warning summary remains in the decision-context card even when the
latest official message describes that warning.

### Health footer

Display the accepted health state:

- CURRENT;
- PARTIAL;
- DEGRADED;
- STALE;
- OFFLINE.

The complete accepted tooltip should remain accessible.

Refresh activity must not replace the last completed health state.

### Operational controls

Preserve the existing controls and behavior:

- Refresh;
- Details;
- Settings;
- Mute or Unmute;
- Test.

The controls should remain outside the primary scrolling region when practical
so they remain accessible while content is scrolled.

No control may be removed in Lane B.

## Fixed visual treatment

Lane B introduces one fixed built-in visual treatment.

Lane B must not add:

- appearance settings;
- configuration keys;
- palette selection;
- gradient-strength controls;
- user-editable color stops;
- reduced-effects controls;
- dark/light mode selection;
- unrestricted custom CSS.

Those belong to Lane C.

## Hero gradient authority

The hero gradient must derive only from:

    state.hero.primary_color

When the hero is unavailable, use a neutral built-in treatment.

The view may create two nearby darkened or neutral-blended variants from the
accepted primary color to provide readable card depth.

A suitable bounded approach is:

- preserve the source hue;
- mix it with a fixed dark neutral at two fixed ratios;
- use the two results as gradient stops;
- retain the unmodified primary color as a small accent when useful.

The algorithm must be deterministic and contained in
`landing_page_view.py`.

It must not map the hero to a different Kp band.

## Text readability

All critical information must remain understandable without color.

The fixed Lane B treatment may use:

- white or near-white text over consistently darkened gradient stops;
- restrained text shadow;
- neutral inset surfaces;
- explicit text labels;
- borders and badges.

Lane B need not implement general user-configurable contrast calculation.

The chosen fixed treatment must remain readable across Kp 0 through Kp 9 and
offline states.

## Operational-hold visual treatment

The hold may control only a separate semantic accent, such as:

- badge class;
- narrow border;
- icon;
- compact banner.

It must not replace the hero gradient.

The view may define fixed semantic classes for:

- G1;
- G2;
- G3;
- G4;
- G5;
- non-G hold;
- unavailable hold.

All hold states must remain textually explicit.

## CSS-provider lifecycle

GTK CSS providers must not accumulate on each refresh.

The view should use:

- one static provider for base card styling;
- at most one reusable dynamic provider for the current hero treatment.

A dynamic provider may be reloaded when state changes.

Do not create and register a new screen-level provider on every render.

## Rendering invariants

Rendering a completed `LandingPageState` must be idempotent.

Repeatedly rendering the same state must not:

- add duplicate widgets;
- add duplicate signal handlers;
- register additional CSS providers;
- append repeated text;
- alter application state;
- trigger a refresh;
- trigger alerts;
- trigger output delivery.

Widgets should be constructed once and mutated during rendering.

## GTK module boundary

`landing_page_view.py` may import GTK or GI.

It must not import:

- `space_weather_monitor.noaa_client`;
- `space_weather_monitor.alert_engine`;
- `space_weather_monitor.notifiers`;
- networking libraries;
- persistence helpers;
- diagnostics that launch subprocesses.

It should consume `LandingPageState` and related presentation dataclasses from
`space_weather_monitor.landing_page`.

The view should not accept a raw `SpaceWeatherSnapshot`.

## Existing Details dialog

Lane B does not redesign the Details dialog.

The existing Details control and dialog behavior must remain available.

Duplicated summary logic in Details may be addressed in a later bounded lane,
but Lane B must not expand its path set to refactor that dialog.

## Existing Settings dialog

Lane B does not add or alter appearance settings.

The existing Settings control and settings behavior must remain available.

No configuration schema or default value may change in Lane B.

## Existing status and tooltip behavior

The accepted data-health result and tooltip must remain available through the
new page.

The new page may relocate them visually, but it must not recreate the
classification policy or discard diagnostic detail.

## Required focused tests

`tests/test_landing_page_view_contract.py` must cover at least:

1. `app.py` imports and calls `build_landing_page_state`.
2. `app.py` passes explicit `now`.
3. `app.py` passes explicit `local_tz`.
4. `app.py` passes output failures.
5. `app.py` delegates rendering to `LandingPageView`.
6. `landing_page_view.py` does not accept or import `SpaceWeatherSnapshot`.
7. `landing_page_view.py` does not import NOAA authority helpers.
8. `landing_page_view.py` does not import alert or notifier modules.
9. the view does not create threads or timers.
10. the view does not perform file writes or persistence.
11. the view constructs a scrollable main-content region.
12. the main window is resizable.
13. existing operational controls remain represented.
14. the hero card represents hero state rather than hold state.
15. the hold has a separate widget or semantic class.
16. the decision-context card contains the four required summaries.
17. the official-context card distinguishes watch context.
18. the health footer remains represented.
19. the dynamic CSS provider is reusable rather than added per render.
20. no appearance or palette configuration keys are introduced.
21. accepted lifecycle methods remain owned by `MonitorWindow`.
22. Lane A source and tests remain unchanged.

Tests should use static source/AST inspection where practical so the complete
suite remains usable without requiring an active display server.

No third-party dependency may be added.

## Existing regression requirements

Lane B must preserve:

- all 27 accepted Lane A tests;
- all 48 earlier baseline tests;
- all lifecycle tests;
- all settings contract tests;
- all NOAA-client tests;
- all alert-engine tests;
- all presentation tests;
- all utility tests.

Focused Lane B tests and the complete regression must pass before review.

## Host smoke requirements

Before acceptance, run the existing isolated smoke tests for:

- Settings dialog behavior;
- graceful shutdown behavior.

Lane B must not weaken either smoke path.

If an existing smoke test fails because of the new GTK structure, treat that as
a regression unless the committed contract is explicitly amended.

## Manual candidate launch

After independent code review, the candidate may be launched directly from the
repository for operator visual review:

    cd $HOME/path/to/kp_index
    PYTHONPATH="$PWD" python3 -m space_weather_monitor

This is not an installation.

Manual review must verify:

- window opens;
- page is resizable;
- main content scrolls;
- hero authority is clear;
- hold state is separate;
- local times are local;
- Refresh works;
- Details opens;
- Settings opens;
- Mute works;
- Test works;
- title-bar close exits gracefully;
- Ctrl+Q exits gracefully;
- no traceback is emitted.

Manual visual review is an operator acceptance step and should occur only after
the implementation diff and automated validation have passed independent
review.

## Installed daily-driver protection

Lane B must not write to:

- `$HOME/.local/share/space-weather-monitor`
- `$HOME/.local/bin/space-weather-monitor`
- `$HOME/.local/share/applications/space-weather-monitor.desktop`

The installed daily driver must remain byte-for-byte unchanged throughout the
Codex implementation and independent review.

## Git restrictions

Codex must leave all Lane B implementation changes:

- unstaged;
- uncommitted.

Codex must not:

- configure a remote;
- create or delete tags;
- switch or create branches;
- reset;
- clean;
- stash;
- rebase;
- merge;
- amend;
- install the candidate.

Local staging and commit may occur only after independent operator review and
explicit acceptance.

## Lane B acceptance criteria

Lane B is eligible for acceptance only when:

1. the three-path implementation boundary is maintained;
2. `LandingPageState` is integrated into the main window;
3. an explicit local timezone is passed;
4. the GTK view consumes resolved presentation state rather than raw source data;
5. the hero number, G scale, interval, and gradient share one authority;
6. retained hold is visually and semantically separate;
7. all required summary cards are present;
8. the page is resizable;
9. main content is scrollable;
10. existing operational controls remain functional;
11. CSS providers do not accumulate;
12. no appearance settings or configuration keys are added;
13. lifecycle behavior remains unchanged;
14. alert and output ordering remains unchanged;
15. focused Lane B tests pass;
16. the complete regression passes;
17. Settings smoke passes;
18. graceful-shutdown smoke passes;
19. independent source-boundary review passes;
20. manual candidate launch passes;
21. title-bar close passes;
22. Ctrl+Q close passes;
23. installed daily-driver paths remain untouched;
24. Git remains local-only with no remote;
25. changes remain unstaged and uncommitted for review.

## Deferred to Lane C

Lane C may later consider:

- palette presets;
- gradient intensity;
- appearance persistence;
- reduced visual effects;
- configurable contrast treatment;
- dark and light appearance behavior;
- bounded color customization.

None of those are authorized in Lane B.

## Deferred to later validation and promotion

The following remain outside Lane B implementation authority:

- installed candidate packaging;
- installed-path replacement;
- daily-driver promotion;
- release-version increment;
- release archive;
- external SHA-256 sidecar;
- production installation;
- publication.

## Required Codex final report

Codex must report:

### Preflight

- repository root;
- branch;
- starting HEAD;
- worktree state;
- index state;
- remote state.

### Authority review

- all governing documents read;
- any ambiguity or conflict.

### Implementation

- exact created paths;
- exact modified paths;
- role of each path;
- builder integration point;
- local-timezone derivation;
- view hierarchy;
- gradient derivation;
- hold separation;
- CSS-provider lifecycle;
- confirmation that protected files remain unchanged.

### Validation

For every command:

- exact command;
- result;
- test count;
- PASS or FAIL.

Include:

- focused Lane B tests;
- focused Lane A tests;
- complete regression;
- settings smoke;
- shutdown smoke;
- whitespace audit;
- generated-cache audit.

### Final repository state

Report:

- `git status --short`;
- tracked modified paths;
- untracked paths;
- staged paths;
- remote state;
- installed-path protection result.

### Bounded findings

Report:

- authority ambiguity;
- contract ambiguity;
- discovered defect;
- deferred issue;
- any reason the three-path boundary could not be maintained.

Leave all implementation changes unstaged and uncommitted.
