# Frontend Architecture

This document is the architectural commitment for GHSCI's web client. It complements [`17_API_DESIGN.md`](17_API_DESIGN.md) (the contract the client consumes) and the operational docs the user-facing surface must reflect: project apply lifecycle (`12_ORCHESTRATION.md`), scenarios (`14_SCENARIO_ARCHITECTURE.md`), reports (`13_REPORTS.md`), and project configuration (`04_CONFIGURATION_MANAGEMENT.md`).

## Status

**Implementation is post-backend-stability** in the migration roadmap. The frontend code already exists in `svelte/` and is incrementally aligned with this architecture during backend phases; the unified architectural pass — including a frontend buildout milestone — happens after the backend catalog is complete (see `20_MIGRATION_STRATEGY.md` Phase 7+ alignment).

The architecture below is therefore the **target contract**, not the current state. Where the existing SvelteKit code already conforms, that is noted; where it diverges, alignment is the buildout milestone's work.

## Why this doc exists

The architecture set was backend-heavy until this addition. The frontend was mentioned in passing across `README.md`, `16_SECURITY_AND_DEPLOYMENT.md`, and `20_MIGRATION_STRATEGY.md` Phase 7, but with no commitment about: route structure, state management, component organization, real-time integration, accessibility, internationalization, or testing. Ad-hoc decisions in any of these become permanent without an explicit choice, so this doc commits.

## Stack decisions

| Concern | Decision | Reason |
|---|---|---|
| Framework | **SvelteKit 2.x** with Svelte 5 (runes era) | Already in `svelte/package.json`. Svelte 5 runes are the v1 baseline. |
| Build | Vite | SvelteKit-native; already configured. |
| Type system | TypeScript strict | Generated SDK requires it; no JS files in `lib/`. |
| Styling | Tailwind CSS + scoped Svelte styles | Tailwind already a dep (autoprefixer/postcss configured); scoped styles for component-specific overrides. |
| UI kit | **shadcn-svelte** (bits-ui + tailwind-variants + `@lucide/svelte`) | Native Svelte 5 primitives; copy-in components owned in-repo. |
| Map | **MapLibre GL** | Already a dep. Open-source, no API key, vector tile native. |
| Charts | **D3 primitives only** (no Chart.js) | Bespoke charts composed from D3 scales/shapes; no off-the-shelf chart library. |
| State management | **Svelte 5 runes-first** (`$state`, `$derived`, `$effect`); per-route loaders for server-fetched data; cross-route stores in `lib/stores/` only when state genuinely spans routes; **`@tanstack/svelte-query` v6** (runes-native) for server-read caching/dedup | No external state library (Redux, Zustand). Svelte 5 is sufficient. |
| API client | **Generated from backend OpenAPI** via `openapi-typescript` (already in deps) | Single-source-of-truth IDL pipeline per `17_API_DESIGN.md`. Hand-written client code forbidden. |
| Form rendering | **JSON-Schema-driven** for project config + scenario authoring; **bespoke** for fixed UI (apply button, run viewer) | The Pydantic v2 → JSON Schema pipeline (per `04_CONFIGURATION_MANAGEMENT.md`) makes generated forms cheap. |
| Testing | Vitest unit + Playwright e2e (already in deps); component tests via Vitest browser playwright | `15_TESTING.md` Tier 1–6 are backend; this doc owns frontend tests. |
| i18n | **Svelte-i18n** or **Inlang/Paraglide** (decision deferred to first multilingual deliverable; see "i18n" below) | Coordinates with the report-rendering localization catalogs from `13_REPORTS.md`. |
| Build target | **`@sveltejs/adapter-static`** with `fallback: 'index.html'` and `precompress: true` (`svelte.config.js`); client-only SPA (`ssr=false` in `+layout.ts`). FastAPI serves the build via `app.frontend()` | Single-machine deployment per `16_SECURITY_AND_DEPLOYMENT.md` / `docs/DEPLOY.md`; one origin ⇒ no CORS. `precompress` is explicit because adapter-static defaults it OFF where adapter-node defaulted it on. |
| CSP | `kit.csp` in **hash** mode; the policy ships as a `<meta>` tag in `index.html` | A static shell has no per-request server to stamp a nonce. The API's own header keeps `default-src 'none'`; the SPA response carries only `frame-ancestors 'none'`, because browsers enforce the INTERSECTION of header and meta and any header fetch directive would block the shell's own hashed bootstrap script. |

Anti-stack: no Next.js, no React, no Vue, no jQuery, no Bootstrap, no hand-written API client, no Redux-style stores when runes suffice, no WebSockets when SSE works.

## Route structure

Routes are **project-scoped**: the open project's id is part of the address, so a
deep link and a second browser tab each mean exactly one thing. The URL is the
input and `projectStore` is the state holder — the `localStorage` pointer
demoted to a *resume hint* consumed only by `/`.

```text
/                                       project picker (redirects to the
                                        pointer'd project when one exists)
/projects/{id}                          Overview — status, readiness, next action
/projects/{id}/analysis                 Analysis — the workspace (see below)
/projects/{id}/data                     raw-source inventory (ingested assets)
/projects/{id}/settings/<slug>          project config, one section per slug
/preferences                            user preferences (theme, map styling)
```

There are **four** project-level destinations — Overview, Analysis, Data,
Settings — because those are the durable user *intents*. There is deliberately no
`/explore`, `/indicators` or `/results`: those were three destinations for one
workflow (configure → run → read → change a setting → run again), and they are
one Analysis workspace now. The flat paths survive only as compatibility
redirects, to be deleted after one release.

**Navigation never starts work.** A route load never issues a mutation. Opening
`/explore` used to fire `POST /data-preparation/run` from a mount effect, so "show me the map"
silently began a ~15-minute job; per [RFC 9110
§9.2.1](https://www.rfc-editor.org/rfc/rfc9110.html#name-safe-methods) a
navigation is a safe, read-only request. Runs are explicit, and the *one* command
(`Run analysis` / `Update analysis` / `Run again`) is labelled from
`analysis.overall_status`.

**The ingest/compute split is progress detail, never structure.** GHSCI runs two
kinds (`data_preparation`, `indicator_computation`) and the reconciler picks. That split may appear
in a detail line describing what a run is doing right now — never as two
commands, two cards, two destinations, two statuses or two vocabularies. In
particular there is no combined progress percentage: the phases count different
things (terminal tasks vs computed indicators against catalog size).

**Where the not-yet-built subsystems go.** Scenarios
(`14_SCENARIO_ARCHITECTURE.md`) are a **modifier inside Analysis** — a selector
in the workspace, compare as a second painted layer; the tile path already
accepts `scenario_id`. Reports (`13_REPORTS.md`) are an **output of Analysis**,
beside Export. Neither becomes a fifth tab: they modify or emit from an existing
intent rather than being one.

Registries (`lib/nav/sections.ts`, `lib/settings/sections.ts`,
`lib/onboarding/manifest.ts`) and pure modules (`lib/settings/readiness.ts`) hold
paths **relative** to the project root; `lib/nav/paths.ts` is the single place the
URL shape is encoded and prefixes them at render.

**Layout strategy:**
- `+layout.svelte` (root) — global chrome (top nav, current-project selector, toast region).
- `+layout.ts` (root) — sets `ssr = false` (client-only SPA).
- `settings/+layout.svelte` — the Settings shell; its section nav is rendered from the registry (`src/lib/settings/sections.ts`).
- Page-level `+page.svelte` per route; server-fetched data flows through `@tanstack/svelte-query` rather than `+page.ts` loaders (no SSR).

## State management

**Svelte 5 runes are the default.** Patterns:

- **`$state`** for component-local state. Forms, toggles, dialog open/closed.
- **`$derived`** for computed views. Filtered lists, formatted strings, validation flags.
- **`$effect`** for side effects (subscribing to SSE, syncing with `localStorage`).
- **Page loaders** (`+page.ts`) for server-fetched data. SvelteKit's `data` prop carries it into the page.
- **Cross-route stores** in `src/lib/stores/` **only** when state genuinely spans routes: - `projectStore` (`project.svelte.ts`) — the **current project** and its **draft config** (see below). - `runsLiveStore` — runs in flight; observed by every page that shows a run-progress badge. - `toastStore` — global notifications. - `themeStore` — light/dark mode preference.

**No Redux.** No `connect`/`mapStateToProps` patterns. Svelte 5's reactivity is sufficient for client state.

**Server reads go through a query cache.** `@tanstack/svelte-query` v6 (runes-native) dedups + caches API reads in-session — reusable factories live in `src/lib/api/queries.ts` (e.g. `regionPreviewQuery`, keyed by the region input with `staleTime: Infinity`, so re-entering a view is an instant cache hit, not a re-POST). The `QueryClient` is provided per-app-instance in the root layout (SSR-safe). This is distinct from `projectStore`, which holds the *editable draft* (local state), not server cache. Cross-reload persistence is handled server-side — see [`CACHING.md`](CACHING.md).

### Current project + draft authoring (`projectStore`)

The web app authors **one current project at a time**. `projectStore` is a runes singleton holding that project's `id` and its `config` (a partial, incrementally-authored draft — see `04_CONFIGURATION_MANAGEMENT.md`, "Draft vs snapshot"):

- **Source of truth** is the backend draft (`GET/PUT /api/v1/projects/{id}/draft`). On open the store **hydrates** from it; on every edit it **autosaves** the whole document (debounced `PUT …/draft`, surfacing a `syncStatus` of synced/saving/error).
- **`localStorage`** holds an offline cache for instant paint **and the current-project-id pointer** (`ghsci_current_project_id`) — so the app **resumes the same project on reload** without a round-trip.
- **Creating a project is minimal** — name only (→ codename → new uuid → `PUT draft`). The remaining identity/metadata is filled in the **General** settings section, not a multi-step wizard (which would duplicate that section). A self-contained **`ProjectSelector`** (over `GET /api/v1/projects`) resumes the current project or offers create when none is open.

**Persistence:**
- `localStorage` for the current-project pointer + draft cache, and user preferences (theme).
- IndexedDB (via `idb-keyval` if needed) for offline cache of large catalogs — deferred until proven needed.

### Appearance (`themeStore`)

Light / dark / system, default system, implemented in `src/lib/stores/theme.svelte.ts` (key `ghsci_theme`). Three decisions worth not re-deriving:

- **The pre-paint guard is an external script, `static/theme.js`, and must stay external.** The CSP is `script-src 'self'` in hash mode, and SvelteKit hashes only its own bootstrap — an inline no-flash script in `app.html` is blocked. A CI smoke check (`test -f build/theme.js`) pins it into the build, because if it vanished the SPA fallback would answer `/theme.js` with the HTML shell and `nosniff` would refuse to run it: no error, just a white flash for every dark-mode user. Note the script is injected *before* SvelteKit's CSP `<meta>`, so the meta never governs it — the real gates are the dev server's CSP header and the e2e `cspGuard` fixture, neither of which runs in CI.
- **The theme is device-level, not account data.** It is deliberately absent from `resetAll`'s `PERSISTED_KEYS` and survives sign-out, the same standing as Paraglide's `PARAGLIDE_LOCALE`. Server-side per-user sync is an explicit non-goal.
- **`static/` is not hashed**, so an updated `theme.js` sits behind Starlette's ETag/heuristic freshness for a window after deploy. Accepted: the file's contract (key, values, `system` fallback) is stable, so a stale copy paired with a new build still resolves sanely.

Surfaces that can't read the CSS tokens take the resolved theme explicitly: the MapLibre basemap (`defaultBasemapStyleFor`), the map data-layer paint builders (a `theme` parameter — the paint modules stay Svelte-free so their unit tests run in the node project), CodeMirror (a `Compartment` swap), and svelte-sonner (which gets `resolved`, never `"system"`).

## API client

**Generated SDK only.** Contract:

- **Source of truth**: backend `openapi.json` (committed to the monorepo per `17_API_DESIGN.md`).
- **Generator**: `openapi-typescript` + a thin typed `fetch` wrapper. Already configured: `npm run generate:api` produces typed clients under `src/lib/api/`.
- **Hand-written API code is forbidden.** The thin wrapper (`src/lib/api/client.ts` or similar) handles base URL, idempotency-key generation per `17_API_DESIGN.md`, and error parsing (RFC 9457 problem+json → typed error objects).
- **Authentication rides on a cookie, so the wrapper injects no header.** The session is `HttpOnly` (`21_MULTI_USER.md`) — deliberately unreadable from JavaScript, which is exactly what makes an XSS unable to exfiltrate it. What the wrapper does own is the **401 policy**: a 401 from a normal route redirects to `/login?next=<validated app-relative path>` exactly once, while a 401 from `/api/v1/auth/*` is passed through — `/me` answering 401 means "anonymous", and redirecting on it would loop the login page against itself.
- **Errors are typed** by mapping `code` field per `17_API_DESIGN.md`'s error vocabulary to TypeScript discriminated union types. Components match on `error.code === "duplicate_run"` to render context-aware UI.
- **Retry semantics**: idempotent reads retry on 5xx; non-idempotent writes retry only with the same `Idempotency-Key` (handled centrally in the wrapper).

## SSE consumption

Runs emit SSE events at `/api/v1/runs/{run_id}/events`. The frontend subscribes from the run detail page and updates `runsLiveStore`.

Pattern in `src/lib/services/sse.ts`:

```text
class RunEventStream {
  private es: EventSource;
  private runStatus = $state<RunStatus>("pending");
  private taskCounts = $state<TaskCounts>({...});

  constructor(runId: string) {
    this.es = new EventSource(`/api/v1/runs/${runId}/events`);
    this.es.addEventListener("run_status", (e) => this.onRunStatus(JSON.parse(e.data)));
    this.es.addEventListener("task_status", (e) => this.onTaskStatus(JSON.parse(e.data)));
  }

  // ... reconnection with Last-Event-ID; close on terminal state.
}
```

Conventions:
- **One stream per run detail page**, opened on mount, closed on navigation away.
- **Reconnection** with `Last-Event-ID` per `17_API_DESIGN.md` SSE conventions; backoff on consecutive failures.
- **Heartbeat tolerance**: connection considered alive if a heartbeat comment line arrives within 30 s (server emits every 15 s).
- **Late-subscriber snapshot**: first event from server is a `run_status` snapshot — page renders from that, then live updates.
- **Fallback to polling**: if EventSource is unavailable (corporate proxies that strip SSE), poll `GET /api/v1/runs/{run_id}` every 2 s. Detected via `EventSource.onerror` after one heartbeat-window failure.

## Component organization

```text
src/lib/components/
  primitives/             # Button, Input, Select, Dialog, Toast, Card, Tabs
  layout/                 # PageHeader, Sidebar
  project/                # ProjectSelector (list + create form + template catalog)
  run/                    # RunBadge, RunProgressBar, RunTimeline, TaskList, RunEventStream
  scenario/               # ScenarioCard, DeltaEditor, ScenarioComparison
  indicator/              # IndicatorCard, IndicatorTable, ResultMap
  config/                 # ConfigForm (json-schema-driven), ConfigPreview
  map/                    # MapView, LayerToggle, FeaturePopup
  charts/                 # ChartContainer, IndicatorHistogram, ComparisonChart
  reports/                # ReportCard, ReportPreview
```

Conventions:
- **One responsibility per component.** No god components.
- **Props are typed.** No `any`; no untyped slots.
- **Snippets over slots** (Svelte 5).
- **Composition over inheritance.** Primitives compose into domain components; domain components compose into page sections.
- **Storybook is deferred** to v2; isolated component examples live in `*.stories.svelte` files for now (rendered via Playwright tests).

**Reusable file upload (`lib/components/ui/file-dropzone/`).** A container/presentational pair,
both region-agnostic so any feature reuses them: **`FileDropzone`** — a presentational primitive
(native `<input type=file>` + HTML5 drag-drop, client-side type/size validation, a11y) that emits a
`File`; **`FileUploadField`** — composes it with the upload call (`lib/api/uploads.ts`), owns the
`idle → uploading → uploaded → error` state, and emits the stored server `path`. Its constraints
come from the backend profile (`uploadProfilesQuery`), so client limits can't drift from what the
server enforces. The **region "file" kind** is the first consumer
(`<FileUploadField kind="region_boundary" …/>`); population raster / GTFS zip / config import reuse
it unchanged.

## Settings sections + schema-driven forms

Config authoring is **modular**: the project config is edited through a registry of **settings sections** (`src/lib/settings/sections.ts`), each `{ slug, label }` mapped to a route under `settings/<slug>/` and a `ConfigSection` editor. **Adding a section = one registry entry + one editor**. The shipped sections are **General**, **Region**, **Population**, **OSM Data**, **Street Network** (travel-mode profile + origin model + topology), **Public transport** (GTFS), **Indicators** (per-indicator overrides + disable), and **Config (YAML)** (annotated import/export). The remaining accessibility-pipeline knobs (`sample_points`/`poi`/`open_space`) round-trip through the store and the YAML editor but have no dedicated editor page yet. The settings shell renders the nav from the registry; each editor binds its slice of `projectStore.config` and rides the store's autosave. No monolithic config form.

The dashboard exposes a **single Settings entry point** (one button, the standard `Settings` gear icon from shadcn-svelte's bundled `@lucide/svelte` set) that routes into the settings shell — the registry-driven **section nav inside the shell** is how sections are reached. So adding a section never adds buttons or chrome anywhere else.

Section editors come in two flavours:

1. **Custom widgets** for sections that need bespoke UX (e.g. the Region editor with its map preview).
2. **Schema-driven forms** — generated from the typed config model's JSON Schema (Pydantic v2 `model_json_schema()` → form) for plain sections. Per `04_CONFIGURATION_MANAGEMENT.md`, a **form ⇄ YAML editor** toggle presents two equivalent views over the same draft document (the YAML editor validates/autocompletes against the same schema). This surface (SJSF + CodeMirror + `codemirror-json-schema`) is a **later slice**; the commitment is **forms are generated from typed schemas**, not a specific library.

**Scenario authoring** reuses the same schema-driven generation for declaring scenario deltas.

## Map and charts

**Maps** (`MapLibre GL`):
- Vector tiles served from the backend's `/api/v1/tiles/{layer}/{z}/{x}/{y}.{format}` endpoint (already a route in the API). Tile bytes originate from the indicator's MVT materialization, persisted as a **PMTiles** archive under `catalog.file_asset` per [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), "Materialization formats". The tile endpoint is a thin shim that range-reads from PMTiles by `(z, x, y)`. The frontend may *also* consume PMTiles directly via the [`pmtiles://`](https://docs.protomaps.com/pmtiles/maplibre) MapLibre protocol when the file_asset is exposed publicly — eliminates per-tile server round-trips at the cost of a single ranged HTTP fetch per tile.
- Layer-per-indicator: each indicator's results render as a styled MapLibre layer with quantile bins. Style per indicator declared in the catalog response. The Results explorer groups the catalog's per-grain slugs into **metric families** (via `GET /api/v1/catalog/metrics`) and offers a family-picker + grain selector (sample_point / grid_cell / region) that chooses which member slug's values paint the map.
- Hovering a feature shows the typed result row + lineage popup.
- Scenario overlay: when a scenario is active, the map renders the scenario's resolved view (using `scenario_id` query param on tile requests, which the tile service honors via the same overlay machinery as repository reads).

**Charts**:
- v1: histograms (per-indicator distribution), comparison bars (baseline vs scenario), spatial-distribution figures (per `13_REPORTS.md`).
- **D3 primitives only** — bespoke charts composed from D3 scales/shapes; no off-the-shelf chart library (no Chart.js).

## Internationalization (i18n)

GHSCI is a Global Observatory tool — multilingual is a real requirement, not a nice-to-have.

Two layers of i18n:

1. **UI strings** (button labels, error messages, table headers) — handled at the SvelteKit layer via a Svelte i18n library.
2. **Indicator / report content** (units, indicator names, long-form descriptions) — handled at the backend layer via the localization catalogs declared in `13_REPORTS.md` ("loader-config assets" with `role='translation_catalog'`). The frontend reads the localized strings from the catalog API responses.

UI string library — candidates evaluated at first localization deliverable:

- **`svelte-i18n`** — well-established, message-format compatible.
- **Inlang / Paraglide** — newer, type-safe, growing momentum.

Architectural rule (committed): **the frontend never hardcodes user-visible strings outside the i18n catalog.** The lint check forbids string literals in JSX-like template contexts beyond small whitelisted cases (numbers, separators).

## Accessibility

**WCAG 2.1 AA target.** Specific commitments:

- All interactive elements keyboard-accessible.
- Visible focus indicators on every focusable element.
- Color contrast ≥ 4.5:1 for body text (Tailwind palette tested).
- ARIA roles on custom components; landmark regions on layouts.
- Forms have associated `<label>` elements and inline error messages announced via `aria-live`.
- Run progress + SSE event arrivals announced via `aria-live="polite"` for screen readers.
- Map and chart components: keyboard navigation alternatives (table view of map data; data table per chart).
- Reduced-motion preference honored (no animations beyond fades).
- Tested with Playwright + axe-core in CI.

## Build and deployment

- **`@sveltejs/adapter-static` build** (`svelte.config.js`), output flat in `svelte/build/` with a generated `index.html`. Client-only SPA (`ssr=false`), so `fallback` is what makes deep links work: any unmatched path returns the shell and the client router takes over.
- **One web-serving process** (per `16_SECURITY_AND_DEPLOYMENT.md` / `docs/DEPLOY.md`): FastAPI serves the build through `app.frontend()`, which is checked only after every API route misses. There is no Node server — the app is client-only, so the one it used to run did nothing but proxy `/api` back to the same uvicorn.
- **One origin ⇒ no CORS.** Client code uses relative `/api/...`, so nothing changes moving local → remote. `CorsSettings.allow_origins` ships empty.
- **Asset paths** are relative; the frontend has no hardcoded hostnames. The single external runtime origin is `https://tiles.openfreemap.org` (basemap style, tiles, glyphs, sprites), enumerated in the CSP.
- **Precompression is not optional.** `precompress: true` produces the `.gz`/`.br` nginx serves via `gzip_static`; without it every cold load ships 2954 KiB instead of 885 KiB, and nothing fails.
- **Hashed assets outlive their release.** `switch.sh` publishes `_app/immutable/**` into a shared, verified, append-only store before the release symlink flips, so a tab holding the previous shell can still load its chunks. See `docs/DEPLOY.md`.
- **Build artifacts** build reproducibly from source (`npm run build`) under a pinned Node (`svelte/.node-version`); nginx terminates HTTPS in front of uvicorn when exposed.

## Frontend testing strategy

**Three tiers**, complementary to the backend's six-tier model in `15_TESTING.md`:

| Tier | Scope | Tools | When |
|---|---|---|---|
| Component unit | One component, mocked dependencies | Vitest + jsdom | Every commit |
| Component integration | Component tree, real API client mocking via MSW | Vitest browser-playwright | Every commit |
| End-to-end | Full app against a running backend + an analysed project | Playwright (`svelte/tests/e2e`, `npm run test:e2e`) | Pre-merge / nightly |

End-to-end tests cover the user-visible counterparts of the backend's apply smoke test (Tier 5 of `15_TESTING.md`):
- Apply a project config; observe SSE events; see run reach `succeeded`; navigate to results.
- Define a scenario; apply it; view the comparison.
- Render a report; download the PDF.

This tier exists to catch what the component tiers structurally cannot: they stub
the map and never produce real CSS. Everything it asserts is a defect that shipped
past svelte-check, eslint, `npm run build` and the whole component suite —
Tailwind emitting nothing for `routes/projects/[project_id]/**` (v4 reads the
brackets as glob syntax) so the map got zero width; a CSP violation from a
dependency fetching a stylesheet off a CDN; a route load firing a mutation.

It runs **serially**: every test mounts a MapLibre map, and parallel workers
exhaust headless Chromium's WebGL context limit, which presents as a missing
canvas rather than as contention.

It reads a project that has already been analysed rather than seeding a fixture —
the defects it guards only appear against real geometry and real values — and
skips with an explicit reason when the API or such a project is absent.

Accessibility tests via `@axe-core/playwright` are **not yet wired**; the tier is
the prerequisite and now exists.

## Project structure (target)

```text
svelte/
  src/
    app.html
    app.css                       # Tailwind base + theme tokens
    routes/                       # SvelteKit routes (flat; single current project)
      +layout.svelte
      +layout.ts                  # ssr = false
      +page.svelte                # landing
      explore/+page.svelte        # the map view
      results/+page.svelte        # choropleth indicator-results map + panel
      indicators/+page.svelte
      data/+page.svelte           # raw-source inventory
      preferences/+page.svelte
      settings/
        +layout.svelte            # Settings shell (registry-driven nav)
        general/+page.svelte
        region/+page.svelte
        population/+page.svelte
        osm/+page.svelte
        network/+page.svelte
        gtfs/+page.svelte
        indicators/+page.svelte
        config/+page.svelte
    lib/
      api/                        # generated SDK + thin wrapper
        client.ts
        generated/                # output of openapi-typescript (gitignored)
        types.ts                  # error types, helpers
      components/                 # see component organization
      services/
        sse.ts                    # RunEventStream
        idempotency.ts            # client-retry helper
      stores/                     # cross-route stores
        currentProject.svelte.ts
        runsLive.svelte.ts
        toast.svelte.ts
        theme.svelte.ts
      state/                      # per-feature state classes (Svelte 5 .svelte.ts files)
      types/                      # shared TS types beyond the generated SDK
      utils/                      # date formatting, uuid, etc.
      i18n/                       # message catalogs
    tests/
      unit/                       # Vitest unit
      e2e/                        # Playwright
```

The current `svelte/src/lib/` already contains `api/`, `components/`, `services/`, `state/`, `stores/`, `types/`, `utils/` directories; the buildout milestone aligns each to the contract above without greenfield rewrites.

## v1 / v2 line

| Item | v1 | v2 |
|---|---|---|
| State management | Svelte 5 runes; small cross-route stores | Same; expand only if real cross-cutting state appears |
| API client | Generated TypeScript SDK | Same |
| SSE | EventSource with reconnection + polling fallback | Same |
| Maps | MapLibre GL | Same |
| Charts library | D3 primitives only (no Chart.js) | Same |
| i18n | Library decision per first multilingual deliverable | Same |
| SSR | Client-only SPA (`ssr=false`) on `@sveltejs/adapter-static`; FastAPI serves the build | Still client-only. SSR would re-break the localStorage fix documented at `routes/+layout.ts` — with SSR on, pages rendered with store defaults and persisted UI state reset on every reload — and it cannot render a WebGL map anyway. |
| Authentication UI | None (single-tenant) | Login flow + project ACL UI per `16_SECURITY_AND_DEPLOYMENT.md` |
| Storybook | None | Add when component library grows past ~30 |
| Web Components export | None | Reserve if reusable components ever need to embed in third-party UIs |
| Real-time collaboration (multi-user editing scenarios) | None | Optional; CRDT layer would be a substantial addition |

## Cross-references

- [`17_API_DESIGN.md`](17_API_DESIGN.md) — the API contract this client consumes.
- [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) — run / task / SSE event payloads.
- [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md) — scenario authoring + comparison surfaces.
- [`13_REPORTS.md`](13_REPORTS.md) — report rendering; localization catalogs.
- [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md) — JSON Schema → web form pipeline.
- [`16_SECURITY_AND_DEPLOYMENT.md`](16_SECURITY_AND_DEPLOYMENT.md) — deployment posture, auth deferred items.
- [`15_TESTING.md`](15_TESTING.md) — backend testing tiers (frontend tiers are this doc).
- [`20_MIGRATION_STRATEGY.md`](20_MIGRATION_STRATEGY.md) — frontend buildout milestone placement.
