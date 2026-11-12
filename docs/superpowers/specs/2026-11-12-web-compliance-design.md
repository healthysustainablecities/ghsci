# Web app compliance: fix the review, and keep it fixed

Date: 2026-11-12. Applies to the SvelteKit app in `svelte/` and the FastAPI security
middleware that serves it (`src/ghsci/api/middleware/security.py`).

## Why

A review of the web app against current web-platform guidance (accessibility, HTML,
CSS, colour, forms, dialogs, performance, security) found eleven problems. Two of them
break promises the project already makes in writing (`18_FRONTEND_ARCHITECTURE.md`
§ Accessibility: "visible focus indicators on every focusable element"; "nested pages
do not create competing main landmarks"). The public accessibility statement
(`/accessibility`) also lists the app's known barriers, so every fix changes what it
must say.

The project owner wants every finding fixed, **including** moving all remaining
hard-coded English into the message catalogue and giving Spanish a machine
translation for everything. The one thing that matters most to them: **the result is
modular and easy to manage.** Each fix is self-contained, and each comes with an
automatic check that stops it coming back, so the app does not drift back into the
same state.

## The findings

| # | Finding | Severity |
|---|---------|----------|
| F1 | Focus indicator vanishes in Windows High Contrast (Forced Colors Mode). 57 `outline-none` + `focus-visible:ring-*`: Tailwind v4's `outline-none` is `outline-style: none`, and the ring is a `box-shadow`, which forced colours remove. | High |
| F2 | Nested `<main>`: `ProjectSelector.svelte:273` renders a `<main>` inside the shell's `<main id="main-content">`. | Medium |
| F3 | The Analysis workspace has no `<h1>`; its first headings are `<h3>` (`LayerPanel`, `DownloadPanel`). | Medium |
| F4 | State shown by background colour only (status dots `bg-ok/busy/attention`, selected `bg-accent`). No `forced-colors` rules anywhere. | Medium |
| F5 | The MFA enrolment QR (`login/+page.svelte:201`) is black squares on `bg-white`; in dark forced colours the background becomes the system Canvas and the code cannot be scanned. | Medium |
| F6 | Hard-coded English: 243 strings in 32 files frozen in `eslint-suppressions.json`; untranslated `<title>`s ("GHSCI — Analysis", "— Data", "— Compare cities"); `aria-label="Dismiss"` in `ui/inline-message`; literal toast messages in `.ts`; MapLibre's own control labels; 127 English messages with no Spanish. Title order is also inconsistent (`GHSCI — X` vs `X — GHSCI`). | Medium |
| F7 | 53 font sizes fixed in px (`text-[11px]` ×42, plus 9, 10, 13, 15 px). | Medium |
| F8 | `<th>` without `scope` in `InvitationsPanel.svelte:237-242`; 1 of 5 tables has a `<caption>`. | Low |
| F9 | CSP has no Trusted Types, no violation reporting, no `'report-sample'`; no COOP/CORP headers. | Low |
| F10 | Dialogs are bits-ui `div` overlays, not native `<dialog>`. | Low |
| F11 | `web-vitals` is used only in e2e; no measurement from real users. | Low |

## Goals

- Every finding above is fixed.
- Every fix ships with an **automatic guard** in CI that fails if the problem
  returns (lint rule, catalogue check, or test).
- Every fix updates the accessibility statement and `18_FRONTEND_ARCHITECTURE.md` in
  the same pull request when it changes what they say.
- The message catalogue stays one file per language, but every key belongs to exactly
  one **feature area**, so it can be translated, reviewed, exported or split by area.
- Every English message has a Spanish translation, machine-made, marked `draft`.

## Non-goals

- Human review of the Spanish. All machine translations stay `draft` in
  `messages/es.review.json`; Spanish stays a `preview` language. Review comes later and
  only flips `draft` → `approved`.
- Splitting the catalogue into per-area files now (approach B below). The design keeps
  that one mechanical step away, nothing more.
- Translating the backend's report and indicator strings (`src/ghsci/i18n/messages/`,
  `src/ghsci/i18n/app/`). They have their own pipeline.
- A visual redesign. Apart from the smallest text growing to the 11 px minimum (W4),
  nothing should look different at default settings.
- Rewriting the basemap or adding text alternatives for its labels (a known, declared
  third-party limitation).

## Anti-goals (would make this a failure even if every finding closed)

- A big-bang pull request that cannot be reverted one fix at a time.
- Fixes with no guard, so the same problem quietly comes back.
- Changing call sites across the app when a fix can live in one shared place (a base
  style, a `ui/` primitive, a helper).
- Renaming existing message keys just for tidiness: every rename churns `en.json`,
  `es.json` and `es.review.json` and breaks parallel branches.
- Enforcing Trusted Types blind, so a sink nobody listed breaks the map or the editor in
  production.
- Collecting any personal or identifying data through performance measurement.

## Constraints

- Client-only SPA (`ssr = false`), built with `adapter-static`, served by FastAPI. The
  SPA's CSP is a `<meta>` tag (hash mode); the server adds only `frame-ancestors` as a
  header. A `<meta>` CSP cannot carry `report-to`, `frame-ancestors` or a
  `Report-Only` policy.
- Tailwind v4. `outline-hidden` is the forced-colours-safe utility (transparent outline,
  made visible by forced colours); `outline-none` is not. Verified in the built CSS.
- Paraglide compiles each message to its own function and the bundler tree-shakes per
  route, so catalogue file layout has no runtime effect.
- `scripts/i18n.mjs` already enforces: sorted files, matching placeholders, every key
  used, review states `approved`/`draft`, language status backed by approvals.
- Existing local ESLint rule `ghsci/no-raw-text` (`eslint-rules/no-raw-text.js`), its
  test in `scripts/no-raw-text.test.mjs`, and bulk suppressions in
  `eslint-suppressions.json`.
- Every deterministic e2e journey runs axe with WCAG 2.0/2.1/2.2 A+AA tags
  (`tests/e2e/deterministic/fixtures.ts`). Those tags do not include axe's
  `best-practice` rules, which is why axe missed F2 and F3.
- Svelte 5 already creates a Trusted Types policy named `svelte-trusted-html` for its
  template cloning (`svelte/src/internal/client/dom/reconciler.js`).
- MapLibre accepts a `locale` option (a patch of its UI string table); `svelte-maplibre-gl`
  passes unknown props through to `MapOptions`.
- Route bundle budget: no PR grows a route's initial graph by more than 15 KiB Brotli
  (`scripts/bundle-budget.mjs`).
- Browser support: Baseline widely available, plus documented fallbacks where the
  guidance requires them.

## Approaches considered

- **A. Independent workstreams, each = fix + guard + docs (chosen).** One pull request
  per concern. Catalogue stays one file per language, grouped by key prefix, with a
  registry of areas.
- **B. As A, but split the catalogue into per-area files now.** Rejected for now:
  Paraglide gains nothing at runtime, there is one team, and the move would churn all
  1,092 messages, the review files and the scripts, conflicting with any parallel
  branch. Common practice splits files for lazy loading (i18next namespaces) or for
  per-team ownership in a translation platform; neither applies yet.
- **C. Layered passes (base styles → primitives → pages → infra → translation).**
  Rejected: each pull request would mix unrelated concerns and no single fix could be
  reverted alone.

The owner picked **A, plus the addition that keeps B open**: an area registry that every
key must belong to, and per-area export/import, so a later split is a script, not a
project.

## Design

### Shared rules for every workstream

Each workstream is one pull request (the i18n extraction may be several, one per area).
Each pull request contains, together:

1. **The fix**, placed in the most central spot that works (base CSS, a `ui/` primitive,
   a helper), not repeated across call sites.
2. **The guard**: a lint rule, catalogue check or test that fails on the old pattern.
   New ESLint rules live in `svelte/eslint-rules/`, registered under the existing
   `ghsci` plugin in `eslint.config.js`, each with a `node --test` file in
   `svelte/scripts/` modelled on `no-raw-text.test.mjs`. A rule bans the pattern
   outright; no bulk suppressions for new rules: the workstream fixes every existing
   case before turning the rule on.
3. **Docs**: the accessibility statement (its issue list and its `PREPARED` date in
   `routes/(auth)/accessibility/+page.svelte`, messages `a11y_*`) and
   `18_FRONTEND_ARCHITECTURE.md` § Accessibility / § i18n, whenever the change alters
   what they say.
4. **Tests** at the tiers the project already uses: Vitest browser tests next to the
   component, deterministic Playwright e2e for page-level behaviour, `node --test` for
   scripts and lint rules, pytest for the Python middleware.

No workstream depends on another except where stated below; any can merge, ship or
revert alone.

### W1 — Focus visible in every colour mode (F1)

- **Fix.** Replace every `outline-none` used on a focusable element with
  `outline-hidden` (same look normally; a transparent 2 px outline that forced colours
  paint visible). This includes the variants `focus:outline-none` and
  `focus-visible:outline-none`, the skip link and `<main tabindex="-1">` in
  `routes/+layout.svelte`, and every `ui/` primitive (button, input, textarea, select,
  checkbox, switch, slider, segmented, dialog close, dropzone, date picker, help hint,
  command, popover, sheet, inline message).
- **Safety net** in `app.css`, unlayered (a layered rule loses to unlayered third-party
  CSS whatever its specificity): under `@media (forced-colors: active)`,
  `:focus-visible { outline: 2px solid Highlight; outline-offset: 2px; }`. This catches
  third-party markup (bits-ui internals, MapLibre controls, sjsf form theme) that the
  codemod cannot reach.
- **Guard.** ESLint rule `ghsci/no-outline-none`: flags the class token `outline-none`
  (with any variant prefix) in Svelte `class` attributes and in string literals passed to
  `cn()`/`tv()`/`clsx`. Plus a Playwright test: with
  `page.emulateMedia({ forcedColors: 'active' })`, tab through the project home and the
  Analysis page and assert every focused element's computed `outline-style` is not
  `none`.

### W2 — Landmarks and headings (F2, F3)

- **Fix.** `ProjectSelector`'s `<main>` becomes a `<div>`. The Analysis page gets one
  `<h1>` (visually hidden, `sr-only`, from a message) and its panels' `<h3>` become `<h2>`
  (`LayerPanel`, `DownloadPanel`, and any other rail panel). The admin layout keeps its
  `<h1>`.
- **Guard.** ESLint rule `ghsci/main-landmark-in-shell-only`: `<main>` is allowed only in
  `src/routes/+layout.svelte` and `src/routes/(auth)/+layout.svelte`. In the e2e axe
  fixture, add these `best-practice` rules alongside the WCAG tags:
  `landmark-no-duplicate-main`, `landmark-one-main`, `page-has-heading-one`,
  `heading-order`, `landmark-unique`, run as a second axe pass (axe's `runOnly` tag
  list and an explicit rule list do not combine). `region` is left out: it flags
  content outside landmarks, which the toaster and skip link are by design. Every
  deterministic journey then fails on these too.
- **Docs.** `18_FRONTEND_ARCHITECTURE.md` already states the rule; add "one `<h1>` per
  view, no skipped levels".

### W3 — State that survives forced colours (F4, F5)

- **Fix, in shared places only.**
  - Status marks (`ok`/`busy`/`attention`/error dots, `ui/status-pill`): add a 1 px
    `border-transparent` border. Forced colours paint transparent borders in the
    system text colour, so the dot stays visible as an outlined mark. The mark already
    sits next to text, so state is never colour-only. Where it does not (builder to
    audit), add the missing text.
  - Selected/active state on rows, menu items, segmented options and choice cards:
    one unlayered `@media (forced-colors: active)` rule in `app.css` giving
    `Highlight` / `HighlightText` to the existing state attributes (`aria-checked`,
    `aria-selected`, `aria-pressed`, `aria-current`, `data-selected`), excluding
    checkboxes and switches, which draw their own indicator. Status dots and progress
    segments get `forced-colors:` utilities with system colours in their one shared
    class table (`conditionClasses.ts`, `segmented-progress.svelte`). Remapping the
    colour tokens globally was rejected: `text-background` icons on `bg-ok` circles
    would vanish.
  - QR code: `forced-color-adjust-none` on the `<svg>`, with explicit white background
    and black modules (already set), per the colour guide's "colour is essential"
    exception.
- **Guard.** Playwright under forced colours: QR `<svg>` has computed
  `forced-color-adjust: none`; a status mark has a non-zero visible border; a selected
  segmented option differs from an unselected one in computed `outline` or
  `background-color`.

### W4 — Text that follows the user's font size (F7)

- **Fix.** Add rem tokens to `@theme` in `app.css`: `--text-2xs: 0.6875rem` (11 px at
  default) with a matching line height. Replace `text-[9px]`, `text-[10px]` and
  `text-[11px]` with `text-2xs` (9 and 10 px grow to the 11 px floor; this is the only
  intended visual change). Replace `text-[13px]` and `text-[15px]` with rem arbitrary
  values (`text-[0.8125rem]`, `text-[0.9375rem]`) or with the nearest token if the
  builder confirms no visible difference matters. No px font sizes in `<style>` blocks
  either.
- **Guard.** ESLint rule `ghsci/no-px-font-size`: flags `text-[<n>px]` class tokens and
  `font-size: <n>px` in Svelte `<style>` and `app.css` (the CSS part may be a small
  `node --test` check in `scripts/` if ESLint does not see the CSS).

### W5 — Table semantics (F8)

- **Fix.** `scope="col"` on every column header (and `scope="row"` on row headers) in
  `AreasPanel`, `GraduatedLegendImplementation`, `UsersPanel`, `InvitationsPanel`,
  `compare/+page.svelte`. Each table gets a `<caption>`: visible when the design has a
  title for it, `sr-only` otherwise, text from a message.
- **Guard.** ESLint rule `ghsci/table-semantics`: every `<th>` has `scope`; every
  `<table>` is named by a `<caption>` child, `aria-label` or `aria-labelledby`. (Three
  tables are already named by `aria-label`; a name is what the guidance requires, and
  rewriting working names to captions is churn.) `SortableHeader` (the
  shared `<th>`) must take `scope` as a prop with default `col`.

### W6 — Security headers, Trusted Types and violation reports (F9)

Two phases, so nothing breaks in production.

- **Phase 1 — observe.**
  - Server: `Reporting-Endpoints: csp="/api/reports/csp"` on SPA responses, and a
    `Content-Security-Policy-Report-Only` header carrying
    `require-trusted-types-for 'script'; trusted-types svelte-trusted-html <app
    policies>; report-to csp`. (A meta CSP cannot be report-only or carry `report-to`,
    hence the header.)
  - `'report-sample'` added to `script-src` in `vite.config.ts`.
  - Endpoint `POST /api/reports/csp`: accepts `application/reports+json` (and the
    legacy `application/csp-report`), size-capped, rate-limited, unauthenticated (the
    browser sends no credentials for reports), writes one structured log line per
    report with query strings and fragments stripped from every URL. Nothing stored in a
    database.
  - App: one module `src/lib/security/trustedTypes.ts` owns every named policy.
    `api/attribution.ts`, the one place that builds an HTML string, goes through a named
    policy (`ghsci-attribution`) whose `createHTML` only accepts what that module itself
    escaped.
  - Headers added on every response: `Cross-Origin-Opener-Policy: same-origin`,
    `Cross-Origin-Resource-Policy: same-origin`. Sign-in uses full-page OAuth
    redirects, not popups (checked: no `window.open`/popup in `lib/components/auth`
    or `routes/(auth)`), so COOP `same-origin` is safe.
- **Phase 2 — enforce.** When the report log shows no Trusted Types violations across
  the deterministic e2e suite and a period of real use (builder proposes the period;
  default one week), move `require-trusted-types-for 'script'` and the `trusted-types`
  allow-list into the enforced meta CSP in `vite.config.ts`. Third-party sinks found in
  phase 1 (MapLibre, CodeMirror, driver.js, svelte-sonner) get either a named policy at
  their call site or, only if unavoidable, a narrow `default` policy that allows the
  listed patterns and reports everything else.
- **Guard.** Pytest: SPA responses carry `Reporting-Endpoints`, the report-only policy,
  COOP and CORP; the endpoint strips query strings and rejects oversize bodies. e2e: the
  deterministic suite runs with the report-only header and fails on any Trusted Types
  violation it observes (`securitypolicyviolation` listener). After phase 2, a CI
  smoke check asserts the built `index.html` meta CSP contains
  `require-trusted-types-for 'script'`.

### W7 — Native `<dialog>` behind the existing wrappers (F10)

- **Fix.** Re-implement the internals of `ui/dialog`, `ui/alert-dialog` and `ui/sheet`
  on native `<dialog>` with `showModal()`, keeping their exported component API
  (`Root`, `Content`, `Title`, `Description`, `Close`, `Cancel`, `Overlay`, `open`
  binding, `onOpenChange`) so the five call sites (`DeleteAccountDialog`,
  `RecentMfaDialog`, `CityCardShare`, `ProjectSelector`, `RunSheet`) do not change.
  - `closedby` chosen per wrapper: `Dialog` → `any` (light dismiss), `AlertDialog` →
    `closerequest` (Esc only; no click-outside on a confirmation), `Sheet` → `any`.
  - Name via `aria-labelledby` to the title; `autofocus` on the first field, or on the
    safe action (Cancel) in an AlertDialog.
  - No `role="dialog"`, `aria-modal`, manual focus trap or `inert` toggling; the browser
    does these. Focus return is the browser's.
  - `::backdrop` replaces `Overlay` (keep `Overlay` as a no-op export, or remove it and
    the three call sites using it — builder's choice).
  - Scroll lock: `html:has(dialog:modal) { overflow: hidden; }` is already effectively
    true (html/body are `overflow: hidden`); keep it explicit.
  - Animation per the `animate-to-from-top-layer` guidance (`@starting-style`,
    `transition-behavior: allow-discrete`), honouring reduced motion.
  - Fallbacks: `closedby` is progressive (Esc and back already close modals); where it
    is unsupported, light dismiss for `Dialog`/`Sheet` falls back to a click handler on
    the dialog element itself when the click lands on the backdrop.
- **Guard.** Already in place: `eslint.config.js` restricts every `bits-ui` import to
  `src/lib/components/ui/` (`no-restricted-imports`). After the migration, extend the
  restriction inside `ui/` so `Dialog`/`AlertDialog` primitives are no longer imported
  at all. Existing component
  tests for the five call sites keep passing unchanged; add wrapper tests for Esc,
  light dismiss (Dialog only), focus return, and the accessible name.
- **Ordering.** Last of the accessibility workstreams; it is the only one that changes
  behaviour users interact with.

### W8 — Real-user Core Web Vitals (F11)

- **Fix.** A small module `src/lib/telemetry/vitals.ts`, loaded after first paint
  (dynamic import, so it stays out of the initial graph), reports LCP, INP and CLS with
  `web-vitals` attribution. Batched and sent once per page lifetime on
  `visibilitychange` → `hidden` with `navigator.sendBeacon` to `POST /api/telemetry/vitals`.
- **Privacy by construction.** Payload is metric name, value, rating, the **route
  template** (`/projects/[project_id]/analysis`, never the real URL), the attribution's
  element selector truncated, navigation type, and the app build id. No user id,
  project id, session, cookies (`sendBeacon` to same origin sends cookies — the
  endpoint must ignore them and not resolve a session), IP not logged.
- **Switch.** Off by default: `DeploymentConfig.telemetry.web_vitals` (new, `false`
  default), exposed to the client through the existing config/bootstrap path; sample
  rate setting (default `1.0` when on, it is a single-tenant tool). The endpoint
  writes one structured log line per metric; no database table.
- **Docs.** Privacy notice (`privacy_*` messages) gains a paragraph describing exactly
  this collection; `18_FRONTEND_ARCHITECTURE.md` and the deployment docs describe the
  switch.
- **Guard.** Unit test on the payload builder: no field outside the allow-list, route
  is a template. Pytest: endpoint ignores cookies, caps size, rejects unknown fields.

### W9 — Catalogue structure: areas, export, import (F6, infrastructure)

- **Area registry.** New file `svelte/messages/areas.json`: each area maps to the key
  prefixes it owns, e.g. `"common": ["app", "try", "trying", "skip", "spinner",
  "value", "dialog", "command", "render", "scale"]`, `"gtfs": ["gtfs"]`,
  `"auth": ["auth", "login", "request", "account", "tokens"]`, … . Existing prefixes are
  **grouped, not renamed** (anti-goal: no key churn). The prefix of a key is everything
  before its first `_`. Each prefix belongs to exactly one area.
- **Check.** `scripts/i18n.mjs` `problems()` gains: every English key's prefix is
  registered; no prefix in two areas; no area with no keys. Coverage output gains a
  per-area line for each language (`es gtfs 115/115 translated, 0 approved`).
- **Export / import.**
  - `npm run i18n -- --missing es [--area gtfs] [--out file.json]` writes the English
    messages that Spanish lacks (optionally one area) as a flat JSON object, sorted.
  - `npm run i18n -- --import es file.json [--status draft]` merges translations into
    `messages/es.json`, marks each imported key `draft` in `es.review.json` (never
    overwriting an `approved` key without `--force`), re-sorts, then runs the full check
    and fails on any placeholder mismatch.
  - These are the only ways machine or human batches enter the catalogue. A later split
    to per-area files (approach B) is a script over `areas.json` plus a `pathPattern`
    list in `project.inlang/settings.json` — not part of this work.
- **Rule coverage widened.**
  - `no-raw-text` stops ignoring `src/lib/components/ui/**` once `"Dismiss"` is a
    message (it is the only raw string there).
  - `no-raw-text` gains a check for string literals with a word in them passed as the
    first argument to `toast(...)`, `toast.success/error/info/warning(...)`.
  - Fix the stale "~1,000 strings" comment in `no-raw-text.js` (the true backlog is
    243).
- **Page titles.** One helper, `pageTitle(section?: string)` in `src/lib/i18n/`, built on
  one message `page_title` with the format `"{section} — GHSCI"` (and plain `GHSCI` with
  no section). Every `<svelte:head><title>` uses it; existing per-page `*_page_title`
  messages either become the `section` argument or are retired. Guard: a small lint rule
  or `no-raw-text` extension that `<title>` content must be a single `{pageTitle(...)}`
  expression.
- **MapLibre controls.** `BaseMap` passes `locale` built from messages (`map_ctrl_*`:
  zoom in, zoom out, reset bearing, fullscreen, attribution toggle, and the rest of
  MapLibre's default table that the app shows). The statement's
  `a11y_issue_map_controls` item is then removed.
- **Docs.** `18_FRONTEND_ARCHITECTURE.md` § i18n documents `areas.json`, the export/
  import commands, the machine-translation policy, and the page-title helper.

### W10 — Move the 243 frozen strings into messages (F6)

- **How.** One pull request per area, largest first, each removing its files from
  `eslint-suppressions.json` with `npx eslint --prune-suppressions`:
  1. **admin** (`UsersPanel`, `SystemMaintenancePanel`, `UserDetail`,
     `InvitationsPanel`, `IssuedInviteLinks`, `AccessRequestsPanel`, `UserProjects`,
     `RecentMfaDialog`, `UserSummaryCards`, `routes/admin/*`) ≈ 120
  2. **data** (`routes/projects/[project_id]/data/+page.svelte`) 28
  3. **auth** (`login`, `invite`, `RequestAccessForm`, `ProviderButtons`) 27
  4. **analysis + map + workflow** (`analysis/+page`, `BaseMap`, `IndicatorsPanel`,
     `RunFailureImplementation`, `AnalysisRail*`, `LayerStyleMenu`,
     `WorkflowStatusBar`, `WorkflowInspectorImplementation`) ≈ 40
  5. **remaining** (`compare`, project home, `AppTopBar`, root routes) ≈ 20
- **Rules for new keys.** Prefix from `areas.json`; semantic names
  (`admin_users_invite_button`, not `admin_text_12`); placeholders for every
  interpolated value, never string concatenation; plural forms through inlang variants
  where a count is shown; one message per sentence, not fragments glued in code.
- **Tests.** Tests that find elements by English text keep working (tests run in
  English); any that break are fixed to use the message function or a role query.
- **Done when** `eslint-suppressions.json` has no `ghsci/no-raw-text` entries, and the
  file is deleted if nothing else uses it.

### W11 — Machine-translate Spanish (F6)

- **How.** After each W10 area lands (and once for the 127 existing gaps), export with
  `--missing es --area <area>`, machine-translate the batch, import with
  `--status draft`. The translator (an AI model; no external translation service, no
  API keys in the repo) is given `src/ghsci/i18n/glossary.csv` and must keep
  placeholders, plural variants and product names (`GHSCI`, `OSM`, `GTFS`) intact; the
  import check enforces placeholders.
- **State.** All machine translations are `draft`; Spanish stays `preview` in
  `languages.json`. `npm run i18n` must report `es` 100 % translated.
- **Statement.** Replace `a11y_issue_translation` ("some screens are still in English")
  with a line saying Spanish is a machine translation pending human review, once
  coverage reaches 100 %.
- **Guard.** `i18n.mjs` gains an option the CI uses, `--require-translated es`, failing
  when any English key lacks a Spanish message. Turned on in the same pull request that
  reaches 100 %, so from then on every new English message needs its Spanish draft in
  the same pull request (exported and imported with the commands above).

## Order

Independent tracks; this is the recommended merge order, not a dependency chain:

1. W1 focus (high severity, mechanical)
2. W2 landmarks/headings, W5 tables, W4 text size, W3 forced-colour states (any order)
3. W9 catalogue infrastructure → W10 per area → W11 per area (W10/W11 depend on W9)
4. W6 phase 1 → (observation period) → W6 phase 2
5. W8 vitals
6. W7 native dialogs

Each pull request updates the accessibility statement's `PREPARED` date and issue list
when it fixes a barrier listed there or one users would notice.

## Done for the whole effort

- `modern-web-guidance legacy-scan src` stays at 0 findings.
- All new lint rules on, with zero suppressions; `eslint-suppressions.json` gone.
- Deterministic e2e green with the extra axe best-practice rules and the
  forced-colours tests.
- `npm run i18n` clean, `es` 100 % translated (all `draft`).
- Trusted Types enforced in the meta CSP; reports flowing to the log.
- Accessibility statement and `18_FRONTEND_ARCHITECTURE.md` describe the result.

## Calls made by the designer (owner to check)

- Existing message prefixes are grouped into areas, never renamed.
- 9 and 10 px text grows to an 11 px (0.6875rem) floor; nothing else changes size.
- `AlertDialog` does not close on click outside; `Dialog` and `Sheet` do.
- Web-vitals collection is off by default, log-only, no database table, no identifiers.
- The CSP report endpoint is unauthenticated, rate-limited and log-only.
- Machine translation is done by an AI model working from the glossary, not by an
  external translation API.
- Native `<dialog>` migration happens behind the existing `ui/` wrapper API, so call
  sites do not change.

## Left to the builder

- Exact message key names (within the rules in W10), and the full `areas.json` grouping.
- The exact set of MapLibre locale strings the app shows.
- Which forced-colour state selectors exist in practice (audit `data-state` and
  `aria-*` attributes in `ui/`).
- The rate limit and size cap for the two new endpoints.
- The observation period before Trusted Types enforcement.
- Whether `ui/alert-dialog`'s `Overlay` stays as a no-op export or is removed with its
  three call sites.
