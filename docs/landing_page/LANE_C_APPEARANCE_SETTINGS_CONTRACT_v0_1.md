# Kp Index Landing-Page Refactor

## Lane C Appearance Settings Contract v0.1

## Status and authority

    LANE_C_CONTRACT_STATUS=AUTHORITATIVE
    BASELINE_VERSION=0.1.6
    REQUIRED_BRANCH=landing-page-refactor
    REQUIRED_STARTING_HEAD=f88012f5bfb5452987adb05f8c3775a92a8a4686
    VERSION_CONTROL=LOCAL_GIT_ONLY
    GIT_REMOTE_CONFIGURED=false
    INSTALLED_DAILY_DRIVER_PROTECTED=true
    LANE_A_PRESENTATION_MODEL_ACCEPTED=true
    LANE_B_GTK_CARD_INTEGRATION_ACCEPTED=true
    LANE_C_CANDIDATE_INSTALLATION_AUTHORIZED=false
    LANE_C_DAILY_DRIVER_PROMOTION_AUTHORIZED=false

This contract governs persistent, bounded appearance controls for the accepted
Lane B GTK landing page.

Lane C is presentation configuration only.

It does not authorize changes to NOAA acquisition, Kp authority, alerts,
notifications, speech, polling, persistence of application state, lifecycle,
installation, packaging, or promotion.

## Repository authority

Repository root:

    $HOME/path/to/kp_index

Protected installed application:

    $HOME/.local/share/space-weather-monitor

Protected command launcher:

    $HOME/.local/bin/space-weather-monitor

Protected desktop launcher:

    $HOME/.local/share/applications/space-weather-monitor.desktop

All Git work remains local.

No Git remote, GitHub publication, push, pull, fetch, network repository
operation, dependency installation, or package installation is authorized.

## Governing authority

Lane C implementation must read and obey:

- `AGENTS.md`
- `BEHAVIOR_CONTRACT.md`
- `docs/landing_page/PHASE1_READ_ONLY_ARCHITECTURE_AUDIT.md`
- `docs/landing_page/LANDING_PAGE_PRESENTATION_CONTRACT_v0_1.md`
- `docs/landing_page/LANE_B_GTK_CARD_INTEGRATION_CONTRACT_v0_1.md`
- this Lane C contract
- accepted Lane A source and tests
- accepted Lane B source and tests

Accepted implementation authority includes:

- `space_weather_monitor/landing_page.py`
- `space_weather_monitor/landing_page_view.py`
- `space_weather_monitor/app.py`
- `tests/test_landing_page.py`
- `tests/test_landing_page_view_contract.py`

If these authorities conflict, implementation must stop before modifying files.

## Objective

Add a bounded Appearance section to the existing Settings dialog and persist
three presentation-only choices:

1. palette preset;
2. hero-gradient strength;
3. reduced visual effects.

The controls must update the accepted Lane B presentation without changing the
underlying operational state.

Appearance changes must be deterministic, validated, persistent, reversible,
and testable.

## Exact configuration keys

Lane C introduces exactly these configuration keys:

    appearance_palette
    hero_gradient_strength
    reduced_visual_effects

No other appearance key is authorized.

### `appearance_palette`

Type:

    string

Allowed values:

    operational
    high_contrast
    low_light

Default:

    operational

### `hero_gradient_strength`

Type:

    string

Allowed values:

    subtle
    standard
    strong

Default:

    standard

### `reduced_visual_effects`

Type:

    boolean

Default:

    false

## Configuration invariants

The three keys must participate in the existing configuration lifecycle:

- default configuration;
- loading;
- merging with older saved configuration;
- validation;
- Apply;
- Save;
- persistence;
- reopening Settings;
- isolated Settings smoke testing.

An older configuration file lacking Lane C keys must load with all three Lane C
defaults.

Unknown palette or gradient values must not crash startup.

Invalid values must be rejected by Settings validation or replaced by a
documented deterministic default during external configuration loading,
consistent with the existing configuration architecture.

Boolean handling must remain strict enough that strings such as `"false"` do
not silently become true merely because they are nonempty.

No migration command or destructive rewrite of the operator's installed
configuration is authorized.

## Palette preset semantics

### `operational`

The default preset.

It preserves the accepted Lane B visual character as closely as practical:

- dark window;
- dark neutral cards;
- hero color derived from `state.hero.primary_color`;
- visible Kp accent;
- restrained borders;
- near-white primary text;
- readable secondary text.

This preset is the compatibility baseline.

### `high_contrast`

A higher-contrast dark presentation.

It may:

- deepen neutral backgrounds;
- increase text-to-surface contrast;
- strengthen card separation;
- strengthen focus and border visibility;
- retain a more visible unmodified Kp accent.

It must not:

- change the hero Kp color authority;
- map Kp values to different colors;
- alter semantic state;
- turn a held class into the hero class;
- use color as the sole state indicator.

### `low_light`

A lower-luminance dark presentation suitable for reduced ambient light.

It may:

- reduce neutral surface brightness;
- reduce nonessential border intensity;
- reduce decorative accent intensity;
- retain readable text and explicit state labels.

It must not:

- obscure warnings;
- remove text labels;
- materially reduce critical-state readability;
- change source authority;
- convert future context into current context.

## Hero-gradient-strength semantics

The gradient-strength setting controls only the visual blending of the accepted
hero color.

The source color remains:

    state.hero.primary_color

Allowed behavior:

### `subtle`

The hero color is blended more strongly toward the active preset's dark neutral
surface.

### `standard`

The accepted Lane B visual baseline.

### `strong`

The hero color has greater visible influence while retaining readable foreground
text.

The setting must not:

- select a new Kp color;
- alter Kp class;
- alter G-scale;
- alter interval;
- alter hero wording;
- alter operational hold;
- alter data health.

## Reduced-visual-effects semantics

When:

    reduced_visual_effects=true

the landing page must avoid the decorative two-stop hero gradient.

A deterministic flat or nearly flat hero surface may be used, derived from:

- `state.hero.primary_color`;
- the selected palette's fixed neutral;
- one fixed blend ratio.

The original hero color may remain as a narrow border or accent.

Reduced effects must not:

- disable color entirely;
- remove semantic borders or badges;
- hide operational hold;
- change any text;
- remove scroll behavior;
- change widget hierarchy;
- change refresh behavior;
- remove focus indication.

No animation, transition, pulsing, flashing, or timed decorative effect may be
introduced in Lane C.

When reduced effects is enabled, the saved gradient-strength choice remains
stored but is visually subordinate.

Disabling reduced effects must restore the saved gradient-strength behavior.

## Appearance precedence

The deterministic visual order is:

1. selected palette defines fixed neutral surfaces and foreground values;
2. hero primary color remains the Kp color authority;
3. gradient strength defines the blend ratio;
4. reduced visual effects may replace the gradient with the bounded flat
   treatment;
5. operational hold applies only its separate semantic badge or border class.

Appearance settings must never affect operational-state derivation.

## Hero authority protection

The following remain owned exclusively by the accepted Lane A presentation
state:

- hero availability;
- hero value;
- hero value text;
- authority label;
- interval;
- Kp class;
- G-scale;
- provisional qualification;
- stale qualification;
- primary Kp color.

Lane C may consume `hero.primary_color`.

It may not recompute it from the numeric value or from another source.

The hero palette and gradient controls must not be influenced by:

- minute Kp;
- completed observation;
- active warning;
- forecast maximum;
- watch;
- outlook;
- operational hold.

## Operational-hold protection

The retained operational hold remains visually and semantically separate.

Appearance settings may alter the fixed styling of the hold badge within a
preset, but must not alter:

- whether the hold is active;
- held Kp class;
- held G-scale;
- hold reason;
- whether the hold exceeds the hero class.

A hold must not control the hero gradient or flat hero treatment.

## GTK-independent appearance state

Lane C should introduce a deterministic GTK-independent appearance model in:

    space_weather_monitor/appearance.py

The module should expose immutable state conceptually equivalent to:

    AppearanceState
      palette
      gradient_strength
      reduced_visual_effects
      window_background
      card_background
      inset_background
      foreground
      secondary_foreground
      border
      focus_accent
      hero_blend_ratio_start
      hero_blend_ratio_end
      hero_flat_blend_ratio

Exact field names may differ when justified by clarity.

The appearance module must:

- import no GTK or GI modules;
- perform no network access;
- perform no file writes;
- perform no configuration persistence;
- create no threads or timers;
- accept a configuration mapping;
- return deterministic immutable state;
- avoid mutating caller-provided mappings;
- define and validate the authorized enum values;
- provide deterministic fallback behavior.

The appearance module must not import:

- `space_weather_monitor.noaa_client`;
- `space_weather_monitor.alert_engine`;
- `space_weather_monitor.notifiers`;
- `space_weather_monitor.models`;
- `space_weather_monitor.landing_page`.

It must not know the current Kp value.

## Appearance builder

Provide one deterministic public function conceptually equivalent to:

    build_appearance_state(config) -> AppearanceState

The builder must derive presentation constants only from the three Lane C
configuration keys.

The builder must not:

- inspect a `SpaceWeatherSnapshot`;
- inspect a `LandingPageState`;
- read environment variables;
- inspect the host GTK theme;
- read files;
- use the wall clock;
- persist corrections.

## GTK view integration

`LandingPageView` must consume the resolved `AppearanceState`.

The preferred rendering boundary is conceptually equivalent to:

    landing_page_view.render(page_state, appearance_state)

or:

    landing_page_view.set_appearance(appearance_state)
    landing_page_view.render(page_state)

Equivalent narrow interfaces are permitted.

The GTK view must not read the complete application configuration mapping.

The view must not independently interpret raw palette names or gradient-strength
names when the appearance builder can resolve them.

Widgets and CSS providers must continue to be created once.

Applying or reapplying appearance must not:

- add duplicate providers;
- add duplicate widgets;
- add duplicate signal handlers;
- change application state;
- fetch data;
- trigger alerts;
- deliver outputs.

## CSS-provider lifecycle

Lane B's provider discipline remains authoritative.

The view may continue using:

- one static provider;
- one reusable dynamic hero provider.

Lane C may reload these providers when appearance changes.

It must not register a new screen-level provider for each Apply, Save, refresh,
or render.

The static provider must be reused.

The dynamic provider must be reused.

Repeatedly applying the same appearance state should avoid unnecessary provider
reloads when practical.

## Runtime integration

`MonitorWindow` remains the owner of the complete application configuration.

During view construction and rendering it must provide a resolved
`AppearanceState`.

Appearance state should be rebuilt:

- during initial window construction;
- after Settings Apply;
- after Settings Save when values changed;
- before rendering when necessary to guarantee coherence.

Appearance changes must update the currently displayed landing page immediately
without requiring:

- a network refresh;
- application restart;
- destruction and reconstruction of the main window;
- re-fetching NOAA data;
- re-evaluating alerts.

The existing snapshot may be re-rendered through the accepted presentation
builder when necessary, but no second network fetch is authorized.

## Settings-dialog integration

Add one Appearance tab to the existing Settings dialog.

The tab must expose exactly:

- Palette;
- Hero gradient;
- Reduced visual effects.

### Palette control

Use a bounded selection control containing:

- Operational;
- High contrast;
- Low light.

### Hero-gradient control

Use a bounded selection control containing:

- Subtle;
- Standard;
- Strong.

### Reduced-effects control

Use a boolean control labeled clearly enough that its effect is understandable
without documentation.

No free-form appearance text field is permitted.

No unrestricted CSS input is permitted.

No color chooser is permitted.

No custom RGB or hexadecimal input is permitted.

## Settings behavior

Preserve existing Settings semantics:

- Apply validates, saves, activates, and keeps the dialog open;
- Save validates, saves, activates, and closes;
- invalid values remain visible with a visible validation error;
- Cancel or close does not apply unsaved changes;
- disabled features retain their configured values.

When Reduced visual effects is selected, the Hero gradient control may remain
enabled so the stored preference stays editable.

Lane C does not authorize disabling or hiding existing settings.

## Settings smoke behavior

The existing isolated Settings smoke test must be expanded through the
authorized `app.py` path so it verifies:

- Appearance tab exists;
- all three controls exist;
- each palette value can be selected;
- each gradient-strength value can be selected;
- reduced-effects can be toggled;
- Apply updates the active view;
- persistence writes the three keys;
- reopening Settings reflects the saved values;
- isolated XDG paths remain in use;
- no operator configuration or state is touched.

No separate smoke-test entrypoint is required.

## Exact intended implementation path set

Lane C implementation is authorized to modify or create exactly:

- `space_weather_monitor/config.py`
- `space_weather_monitor/appearance.py`
- `space_weather_monitor/app.py`
- `space_weather_monitor/landing_page_view.py`
- `tests/test_appearance_settings.py`

Path roles:

### `space_weather_monitor/config.py`

Add the three exact defaults and bounded validation support.

Do not alter unrelated defaults or persistence behavior.

### `space_weather_monitor/appearance.py`

New pure deterministic appearance-state module.

### `space_weather_monitor/app.py`

Add the Appearance Settings tab and integrate resolved appearance state with the
accepted view.

Expand the existing isolated Settings smoke assertions only within this file.

Preserve all existing callback, alert, refresh, persistence, dialog, and
lifecycle ownership.

### `space_weather_monitor/landing_page_view.py`

Consume the resolved appearance state and reload the existing reusable CSS
providers safely.

Do not add authority logic.

### `tests/test_appearance_settings.py`

Add focused pure and static contract tests covering the full Lane C boundary.

No other path is authorized.

## Protected paths

Lane C must not modify:

- `AGENTS.md`
- `BEHAVIOR_CONTRACT.md`
- `README.md`
- `CHANGELOG.md`
- `SHA256SUMS`
- `install.sh`
- `uninstall.sh`
- `run-tests.sh`
- `space_weather_monitor/landing_page.py`
- `space_weather_monitor/models.py`
- `space_weather_monitor/noaa_client.py`
- `space_weather_monitor/presentation.py`
- `space_weather_monitor/util.py`
- `space_weather_monitor/alert_engine.py`
- `space_weather_monitor/notifiers.py`
- `space_weather_monitor/main.py`
- `space_weather_monitor/diagnostics.py`
- existing tests;
- all committed landing-page authority documents.

If an existing test must change, implementation must stop and request path
expansion.

## Data and alert protection

Lane C must not alter:

- NOAA URLs;
- NOAA response parsing;
- source selection;
- current three-hour authority;
- minute fallback;
- completed-observation fallback;
- operational hold;
- active-warning precedence;
- forecast maximum;
- watch selection;
- outlook arithmetic;
- health classification;
- alert thresholds;
- alert re-arming;
- notification delivery;
- speech delivery;
- quiet hours;
- mute behavior;
- polling interval;
- timeout behavior;
- stale intervals.

## Lifecycle protection

The accepted lifecycle remains unchanged:

- one-shot initial idle refresh;
- periodic timer callback;
- daemon refresh worker;
- result suppression after shutdown begins;
- title-bar close;
- Ctrl+Q;
- SIGINT;
- SIGTERM;
- source removal;
- best-effort state save;
- explicit GTK application quit.

Appearance work must not move lifecycle ownership into the view or appearance
module.

## Backward compatibility

A configuration created by v0.1.6 or by Lane B must continue to load.

Missing appearance keys must merge to defaults.

The existing installed daily driver is not required to understand the new keys
because it remains protected and unmodified.

Lane C must not modify the operator's installed configuration during candidate
tests.

## Required reference states

Focused tests must cover at least:

### DEFAULT_APPEARANCE

No Lane C keys supplied.

Expected:

    palette=operational
    gradient_strength=standard
    reduced_visual_effects=false

### OPERATIONAL_SUBTLE

Operational palette with subtle gradient.

### OPERATIONAL_STRONG

Operational palette with strong gradient.

### HIGH_CONTRAST_STANDARD

High-contrast palette with standard gradient.

### LOW_LIGHT_STANDARD

Low-light palette with standard gradient.

### REDUCED_EFFECTS

Reduced effects enabled.

Expected:

- flat bounded hero treatment;
- saved gradient strength retained;
- no authority change.

### UNKNOWN_PALETTE

Unknown externally loaded palette value.

Expected deterministic fallback or bounded validation result.

### UNKNOWN_GRADIENT_STRENGTH

Unknown externally loaded gradient-strength value.

Expected deterministic fallback or bounded validation result.

### LEGACY_CONFIG

Configuration lacking every Lane C key.

Expected defaults merged without error.

### APPLY_WITHOUT_REFRESH

Changing appearance updates the existing landing page without a network request.

### REPEATED_APPLY

Applying the same appearance repeatedly does not accumulate providers or
handlers.

### HERO_AUTHORITY_UNCHANGED

Appearance differences do not alter any accepted hero semantic field.

### HOLD_AUTHORITY_UNCHANGED

Appearance differences do not alter operational-hold state.

## Focused test requirements

`tests/test_appearance_settings.py` must cover at least:

1. exact default keys and values;
2. exact allowed palette values;
3. exact allowed gradient values;
4. strict reduced-effects default;
5. deterministic immutable appearance state;
6. no GTK import in `appearance.py`;
7. no raw snapshot or Kp authority in `appearance.py`;
8. legacy configuration fallback;
9. invalid palette handling;
10. invalid gradient handling;
11. no mutation of input configuration;
12. distinct preset neutral surfaces;
13. deterministic gradient blend ratios;
14. reduced-effects precedence;
15. app.py constructs an Appearance tab;
16. all three controls exist;
17. bounded selection values are represented;
18. Apply rebuilds and activates appearance state;
19. Save preserves existing behavior;
20. the view consumes `AppearanceState`;
21. the view does not consume the full configuration mapping;
22. hero CSS still derives from `hero.primary_color`;
23. hold remains absent from hero-treatment derivation;
24. static provider is reused;
25. dynamic provider is reused;
26. repeated appearance application is idempotent;
27. no custom CSS or color chooser is added;
28. no network refresh is triggered solely by appearance Apply;
29. Lane A source and tests remain byte-identical;
30. Lane B source authority and tests remain protected except for the authorized
    `landing_page_view.py` integration change;
31. lifecycle ownership remains in `MonitorWindow`;
32. installed paths are not referenced as write targets.

Tests should use pure execution and static AST inspection where practical.

No active display server should be required for the focused test suite.

No third-party dependency may be added.

## Validation requirements

Before Lane C can be reviewed, Codex must run:

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
      -s tests \
      -p 'test_appearance_settings.py' \
      -v

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
      -s tests \
      -p 'test_landing_page_view_contract.py' \
      -v

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
      -s tests \
      -p 'test_landing_page.py' \
      -v

    PYTHONDONTWRITEBYTECODE=1 ./run-tests.sh

    git diff --check

Codex must also run:

- existing isolated Settings smoke;
- existing shutdown smoke;
- generated-cache audit;
- exact changed-path audit;
- staged-path audit confirming the index remains empty;
- remote audit confirming no remote exists.

The Settings smoke must use isolated XDG directories.

The shutdown smoke must use isolated XDG directories.

## Manual review

After independent source and automated runtime review, the repository candidate
may be launched manually.

Manual review must verify:

- Appearance tab exists;
- each palette can be applied immediately;
- each gradient strength can be applied immediately;
- reduced effects visibly removes the decorative gradient;
- saved settings survive closing and reopening Settings;
- Cancel does not apply unsaved changes;
- hero value, authority, G-scale, interval, and Kp color authority remain
  coherent;
- hold remains separate;
- text remains readable;
- resizing and scrolling remain usable;
- title-bar close exits cleanly;
- Ctrl+Q exits cleanly;
- no traceback occurs.

Manual review is not authorization to install or promote the candidate.

## Git restrictions

Codex must leave Lane C implementation:

- unstaged;
- uncommitted.

Codex must not:

- stage;
- commit;
- amend;
- reset;
- clean;
- stash;
- switch branches;
- create branches;
- delete branches;
- create tags;
- delete tags;
- rebase;
- merge;
- configure remotes;
- change Git configuration;
- install the candidate.

Operator commit authority begins only after independent review and manual
acceptance.

## Lane C acceptance criteria

Lane C becomes eligible for acceptance only when:

1. the exact five-path boundary is maintained;
2. all three configuration keys exist with exact defaults;
3. legacy configuration loads with defaults;
4. invalid enum values are handled deterministically;
5. one pure immutable appearance model exists;
6. palette presets are bounded;
7. gradient strengths are bounded;
8. reduced-effects precedence is deterministic;
9. the view consumes resolved appearance state;
10. the view does not read the complete application configuration;
11. hero color authority remains `hero.primary_color`;
12. operational hold remains separate;
13. static and dynamic CSS providers remain reusable;
14. repeated Apply does not accumulate providers;
15. Appearance tab contains exactly the three authorized controls;
16. Apply updates the current page without network refresh;
17. Save persists and closes;
18. Cancel does not apply unsaved values;
19. Settings smoke passes;
20. shutdown smoke passes;
21. focused Lane C tests pass;
22. Lane B focused tests pass;
23. Lane A focused tests pass;
24. complete regression passes;
25. independent source review passes;
26. manual appearance review passes;
27. title-bar close passes;
28. Ctrl+Q passes;
29. installed daily-driver paths remain untouched;
30. Git remains local-only with no remote;
31. candidate remains uninstalled;
32. implementation remains unstaged and uncommitted for review.

## Deferred work

Lane C does not authorize:

- unrestricted custom colors;
- color chooser;
- hexadecimal color input;
- arbitrary CSS;
- light mode;
- automatic host-theme following;
- animated backgrounds;
- flashing or pulsing effects;
- font family selection;
- font-size controls;
- compact-density controls;
- alternate card layouts;
- Details-dialog redesign;
- notification appearance;
- desktop-notification styling;
- candidate installation;
- version increment;
- packaging;
- promotion;
- publication.

Those require separate authority.

## Required Codex final report

Codex must report:

### Preflight

- repository root;
- branch;
- starting HEAD;
- starting worktree state;
- starting index state;
- remote state.

### Authority review

- every governing file read;
- any conflict or ambiguity.

### Implementation

- exact modified paths;
- exact new paths;
- role of each path;
- exact configuration keys and defaults;
- immutable appearance-state structure;
- palette semantics;
- gradient semantics;
- reduced-effects precedence;
- Settings-tab integration;
- immediate Apply behavior;
- persistence behavior;
- CSS-provider lifecycle;
- confirmation that hero and hold authority remain unchanged;
- confirmation that the five-path boundary was maintained.

### Validation

For each command:

- exact command;
- exit result;
- test count;
- PASS or FAIL.

Include:

- Lane C focused tests;
- Lane B focused tests;
- Lane A focused tests;
- complete regression;
- Settings smoke;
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
- installed-path protection;
- candidate-installation state.

### Bounded findings

Report:

- authority ambiguity;
- contract ambiguity;
- implementation defect;
- test defect;
- deferred issue;
- any requested path expansion.

Leave all changes unstaged and uncommitted.
