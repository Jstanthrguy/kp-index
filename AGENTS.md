# AGENTS.md

## Scope

These instructions apply to the entire repository unless a more specific
`AGENTS.md` exists in a descendant directory.

This repository is the local development candidate for Space Weather Monitor /
Kp Index. It is not the installed daily driver.

## Repository authority

Repository root:

    $HOME/path/to/kp_index

Version-control policy:

- The operator-approved SSH `origin` remote at
  `git@github.com:Jstanthrguy/kp_index.git` is permitted.
- Remote presence does not authorize network operations or publication.
- Do not add, remove, rename, or modify Git remotes without
  explicit operator authorization.
- Do not push, fetch, pull, clone, publish, or otherwise contact
  a remote repository without explicit authorization for that
  specific operation.
- Network access is prohibited unless the operator explicitly authorizes it for
  a particular task.
- Do not install packages or add external dependencies without explicit
  authorization.

Protected installed daily driver:

    $HOME/.local/share/space-weather-monitor

Protected command launcher:

    $HOME/.local/bin/space-weather-monitor
    $HOME/.local/bin/kp-history-sidecar

Protected desktop launcher:

    $HOME/.local/share/applications/space-weather-monitor.desktop
    $HOME/.local/share/applications/kp-history-sidecar.desktop

Do not modify, replace, install over, or test-write into those installed paths
unless a task explicitly authorizes candidate installation or promotion.

## Mandatory preflight

Before editing, verify and report:

1. `pwd`
2. `git branch --show-current`
3. `git rev-parse HEAD`
4. `git status --porcelain=v1 --untracked-files=all`
5. `git diff --cached --name-only`
6. `git remote -v`

The task prompt may specify an exact branch, HEAD, and clean-state requirement.

If any required authority check fails:

- stop before modifying files;
- report the exact mismatch;
- do not repair, reset, switch branches, clean files, or alter Git state unless
  explicitly instructed.

## Required authority reading

For landing-page work, read these committed documents completely before
implementation:

- `docs/landing_page/PHASE1_READ_ONLY_ARCHITECTURE_AUDIT.md`
- `docs/landing_page/LANDING_PAGE_PRESENTATION_CONTRACT_v0_1.md`

Also read the relevant portions of:

- `BEHAVIOR_CONTRACT.md`
- `README.md`
- existing implementation modules;
- existing focused tests;
- the task-specific prompt.

The task prompt may narrow the authorized lane and path set. It does not silently
relax repository protections, local-only Git policy, installed-path protection,
or the prohibition on staging and committing.

When authorities conflict or appear incomplete, stop and report the conflict
rather than inventing policy.

## Accepted Kp authority model

Preserve the accepted distinction among:

- current operational three-hour Kp;
- developing one-minute provisional Kp;
- latest completed three-hour observation;
- active NOAA warning;
- retained operational hold;
- forecast maximum;
- watch and outlook context.

The accepted primary operational value is already resolved in
`SpaceWeatherSnapshot.kp`.

Presentation code must not independently replace or reselect that primary value
from minute, observed, warning, hold, or forecast data unless a later committed
contract explicitly changes the authority model.

A stronger retained hold must remain separate from the primary numeric Kp.

The hold must not silently alter:

- the primary number;
- its Kp class;
- its G-scale label;
- its interval;
- its primary color.

Forecasts, watches, and outlook probabilities are future context. They must not
be presented as current measured conditions.

The developing one-minute value is provisional trend context and must not become
an authoritative alert trigger or independently re-arm threshold alerts.

## Architectural boundaries

Prefer deterministic, GTK-independent presentation logic in pure modules.

Pure presentation modules must:

- import no GTK or GI modules;
- perform no network access;
- perform no file-system writes;
- create no threads or timers;
- trigger no alerts;
- deliver no notifications or speech;
- persist no configuration or application state;
- avoid mutating caller-provided snapshots or configuration mappings;
- accept explicit time inputs for time-dependent behavior.

GTK widgets should render already-resolved presentation state rather than
independently determine authority, severity, wording, or source precedence.

Preserve the accepted refresh and shutdown lifecycle unless the task explicitly
authorizes lifecycle work.

Do not alter alert triggering, re-arming, speech, notification, NOAA parsing,
source authority, persistence, refresh scheduling, or shutdown behavior merely
to simplify presentation work.

## Change control

Modify only paths explicitly authorized by the task.

Before changing an additional path:

- stop;
- identify the path;
- explain why it is required;
- explain why the authorized path set is insufficient;
- wait for operator authorization.

Do not perform opportunistic cleanup, broad formatting, unrelated renaming, or
dependency modernization.

Do not modify committed authority documents unless the task explicitly
authorizes documentation changes.

Do not update `SHA256SUMS` during an implementation lane unless the task
explicitly requires it.

Do not write outside the repository.

Do not install the development candidate.

## Git restrictions

Unless the operator explicitly instructs otherwise:

- do not stage files;
- do not commit;
- do not create or delete tags;
- do not create, delete, rename, or switch branches;
- do not rebase;
- do not merge;
- do not amend;
- do not reset;
- do not clean;
- do not stash;
- do not configure a remote;
- do not change Git configuration.

Leave implementation output unstaged and uncommitted for independent review.

## Implementation quality

Use the Python standard library and existing project dependencies.

Follow the existing code style and unittest conventions.

Use small immutable structures for resolved presentation state when practical.

Keep source selection, state derivation, formatting, and widget mutation
separable and testable.

Use timezone-aware datetimes.

Time-dependent tests must supply fixed times and explicit timezones rather than
depend on the host clock or host timezone.

Represent unavailable and partial states deterministically. Supporting-source
failure must not erase a valid primary Kp.

Color must remain supplementary. Important conditions must remain explicit in
text and numbers.

## Validation requirements

Run all task-specific focused tests.

Run the complete project regression:

    PYTHONDONTWRITEBYTECODE=1 ./run-tests.sh

Run whitespace validation:

    git diff --check

Audit generated Python files:

    find . -path './.git' -prune -o \
      \( -type d -name '__pycache__' -o \
         -type f -name '*.pyc' -o \
         -type f -name '*.pyo' \) -print

Remove only generated cache files created by the current work. Do not delete
unknown files or use broad cleanup commands.

A task is not complete when focused tests pass but the complete regression
fails.

## Final report

Report all of the following before finishing:

### Preflight

- repository root;
- branch;
- starting HEAD;
- starting worktree state;
- starting index state;
- Git remote state.

### Implementation

- exact changed and created paths;
- concise purpose of each path;
- important design decisions;
- confirmation that the authorized path boundary was maintained;
- confirmation that installed paths were untouched.

### Validation

For each command:

- exact command;
- exit result;
- test count when applicable;
- PASS or FAIL.

Include focused tests, complete regression, `git diff --check`, and generated
cache audit.

### Final repository state

Report:

- `git status --short`;
- `git diff --stat`;
- `git diff --name-only`;
- `git diff --cached --name-only`;
- `git remote -v`;
- whether the installed daily driver was touched.

### Bounded findings

Report any:

- authority ambiguity;
- contract ambiguity;
- discovered defect;
- deferred issue;
- reason the authorized path set could not be maintained.

Do not stage or commit the implementation.
