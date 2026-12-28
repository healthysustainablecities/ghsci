# Frontend Architecture

This document is the architectural commitment for GHSCI's web client. It complements [`17_API_DESIGN.md`](17_API_DESIGN.md) (the contract the client consumes) and the operational docs the user-facing surface must reflect: project apply lifecycle (`12_ORCHESTRATION.md`), scenarios (`14_SCENARIO_ARCHITECTURE.md`), reports (`13_REPORTS.md`), and project configuration (`04_CONFIGURATION_MANAGEMENT.md`).

## Status

**Implemented and normative.** This document describes the current Svelte
application and the constraints new frontend work must preserve. The next
architectural programme is ADR
[`0009-svelte5-artifact-driven-frontend.md`](../adr/0009-svelte5-artifact-driven-frontend.md):
the deterministic release gates, authoritative artifact read model, atomic
result-generation publication, artifact-driven workspace, focused runes controllers,
locally owned UI primitive boundary, and typed project navigation registry are
implemented. Heavy map, chart, editor, analysis-panel and notification renderers
cross a shared, retryable client-activation boundary and are measured from Vite's
emitted dependency graph rather than inferred from source imports.

## Why this doc exists

The architecture set was backend-heavy until this addition. The frontend was mentioned in passing across `README.md`, `16_SECURITY_AND_DEPLOYMENT.md`, and `20_MIGRATION_STRATEGY.md` Phase 7, but with no commitment about: route structure, state management, component organization, real-time integration, accessibility, internationalization, or testing. Ad-hoc decisions in any of these become permanent without an explicit choice, so this doc commits.

## Stack decisions

| Concern | Decision | Reason |
|---|---|---|
| Framework | **SvelteKit 3.x** with Svelte 5 (runes era) | Already in `svelte/package.json`. Svelte 5 runes are the v1 baseline. |
| Build | Vite | SvelteKit-native; already configured. |
| Type system | TypeScript strict | Generated SDK requires it; no JS files in `lib/`. |
| Styling | Tailwind CSS + scoped Svelte styles | Tailwind already a dep (autoprefixer/postcss configured); scoped styles for component-specific overrides. |
| UI kit | **shadcn-svelte** (bits-ui + tailwind-variants + `@lucide/svelte`) | Native Svelte 5 primitives; copy-in components owned in-repo. Domain code imports only from `lib/components/ui`; ESLint enforces that `bits-ui` remains an implementation detail of this boundary. |
| Map | **MapLibre GL** | Already a dep. Open-source, no API key, vector tile native. |
| Charts | **D3 primitives only** (no Chart.js) | Bespoke charts composed from D3 scales/shapes; no off-the-shelf chart library. |
| State management | **Svelte 5 runes-first** (`$state`, `$derived`, `$effect`); cross-route stores in `lib/stores/` only when state genuinely spans routes; **`@tanstack/svelte-query` v6** for client-side server-read caching/dedup | This deployment is a client-only SPA, so API reads use typed query factories rather than SvelteKit server loaders. No external client-state library is needed. |
| API client | OpenAPI-generated TypeScript schema + one thin typed `openapi-fetch` client; query/command wrappers compose endpoint calls | The IDL is generated rather than duplicated. Application-specific cache keys, cancellation, idempotency and problem mapping remain handwritten, typed boundary code. |
| Form rendering | **JSON-Schema-driven** for project config + scenario authoring; **bespoke** for fixed UI (apply button, run viewer) | The Pydantic v2 → JSON Schema pipeline (per `04_CONFIGURATION_MANAGEMENT.md`) makes generated forms cheap. |
| Testing | Vitest unit + Playwright e2e (already in deps); component tests via Vitest browser playwright | `15_TESTING.md` Tier 1–6 are backend; this doc owns frontend tests. |
| i18n | **Inlang/Paraglide** (`project.inlang`, `messages/en.json`) | Type-safe generated messages are implemented; migration of remaining hardcoded product copy is incremental. |
| Build target | **`@sveltejs/adapter-static`** with `fallback: 'index.html'` and `precompress: true` (`vite.config.ts`); client-only SPA (`ssr=false` in `+layout.ts`). FastAPI serves the build via `app.frontend()` | Single-machine deployment per `16_SECURITY_AND_DEPLOYMENT.md` / `docs/DEPLOY.md`; one origin ⇒ no CORS. `precompress` is explicit because adapter-static defaults it OFF where adapter-node defaulted it on. |
| CSP | `kit.csp` in **hash** mode; the policy ships as a `<meta>` tag in `index.html` | A static shell has no per-request server to stamp a nonce. The API's own header keeps `default-src 'none'`; the SPA response carries only `frame-ancestors 'none'`, because browsers enforce the INTERSECTION of header and meta and any header fetch directive would block the shell's own hashed bootstrap script. |

Anti-stack: no Next.js, no React, no Vue, no jQuery, no Bootstrap, no
hand-authored endpoint schemas or untyped fetch calls, no Redux-style stores when
runes suffice, and no WebSockets or SSE while terminal-aware query polling meets
the workflow contract.

## Route structure

Routes are **project-scoped**: the open project's id is part of the address, so a
deep link and a second browser tab each mean exactly one thing. The URL is the
input and `projectStore` is the state holder — the `localStorage` pointer
demoted to a *resume hint* consumed only by `/`.

```text
/                                       project picker (redirects to the
                                        pointer'd project when one exists)
/projects/{id}                          Overview — one map with the city's figures on a card (four topics; the figure chosen is the map) and address lookup, once there are results; else status, readiness, next action
/projects/{id}/analysis                 Analysis — the workspace (see below)
/projects/{id}/data                     raw-source inventory (ingested assets)
/projects/{id}/settings/<slug>          project config, one section per slug
/compare?projects=<id>,<id>             cities' whole-city figures side by side
/preferences/<section>                  app preferences (maps, appearance, language),
                                        one section per page, laid out like Settings
```

There are **four** project-level destinations — Overview, Analysis, Data,
Settings — because those are the durable user *intents*. There is deliberately no
`/explore`, `/indicators` or `/results`: those were three destinations for one
workflow (configure → run → read → change a setting → run again), and they are
one Analysis workspace now.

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
- **`$effect`** for side effects (map lifecycle wiring, syncing with `localStorage`).
- **TanStack Query factories** for server-fetched data. The app is client-only;
  `+page.server.ts` and SSR loaders are not part of this deployment.
- **Cross-route stores** in `src/lib/stores/` **only** when state genuinely spans routes: `projectStore` (`project.svelte.ts` — the current project and its draft config, see below), `themeStore`, `prefsStore` (map styling/classification preferences), the onboarding store, and small per-surface persistence helpers (`exploreLayerVisibility`).

**No Redux.** No `connect`/`mapStateToProps` patterns. Svelte 5's reactivity is sufficient for client state.

**Server reads go through a query cache.** `@tanstack/svelte-query` v6 (runes-native) dedups + caches API reads in-session — reusable factories live in `src/lib/api/queries.ts` (e.g. `regionPreviewQuery`, keyed by the region input with `staleTime: Infinity`, so re-entering a view is an instant cache hit, not a re-POST). The `QueryClient` is provided per-app-instance in the root layout (SSR-safe). This is distinct from `projectStore`, which holds the *editable draft* (local state), not server cache. Cross-reload persistence is handled server-side — see [`CACHING.md`](CACHING.md).

### Current project + draft authoring (`projectStore`)

The web app authors **one current project at a time**. `projectStore` is a runes singleton holding that project's `id` and its `config` (a partial, incrementally-authored draft — see `04_CONFIGURATION_MANAGEMENT.md`, "Draft vs snapshot"):

- **Source of truth** is the backend draft (`GET/PUT /api/v1/projects/{id}/draft`). On open the store **hydrates** from it; on every edit it **autosaves** the whole document (debounced `PUT …/draft`, surfacing a `syncStatus` of synced/saving/error).
- **No edit is lost or replaced unasked.** A draft that could not be read opens nothing, so the cached copy is never edited or saved. Each save names the version it was made on (`If-Match`); a 412 means another tab or person saved since, and the settings pages offer to load the latest or keep one's own. A tab that comes back to the front reads the draft again when it holds no edit. A refused save keeps its reason in `failure`, and `open`/`leave` refuse to drop the edit until `reload` puts the server's settings back. A save nobody answered is sent again unchanged before a newer one, so that it cannot conflict with itself.
- **`localStorage`** holds a copy of the draft, which names the project in the top bar while the real one is read, **and the current-project-id pointer** (`ghsci_current_project_id`) — so the app **resumes the same project on reload** without a round-trip.
- **Creating a project is minimal** — name only (→ codename → new uuid → `PUT draft`). The remaining identity/metadata is filled in the **General** settings section, not a multi-step wizard (which would duplicate that section). A self-contained **`ProjectSelector`** (over `GET /api/v1/projects`) resumes the current project or offers create when none is open.

**Persistence:**
- `localStorage` for the current-project pointer + draft cache, and user preferences (theme).
- IndexedDB (via `idb-keyval` if needed) for offline cache of large catalogs — deferred until proven needed.

### Appearance (`themeStore`)

Light / dark / system, default system, implemented in `src/lib/stores/theme.svelte.ts` (key `ghsci_theme`). Three decisions worth not re-deriving:

- **The pre-paint guard is an external script, `static/theme.js`, and must stay external.** The CSP is `script-src 'self'` in hash mode, and SvelteKit hashes only its own bootstrap — an inline no-flash script in `app.html` is blocked. A CI smoke check (`test -f build/theme.js`) pins it into the build, because if it vanished the SPA fallback would answer `/theme.js` with the HTML shell and `nosniff` would refuse to run it: no error, just a white flash for every dark-mode user. Note the script is injected *before* SvelteKit's CSP `<meta>`, so the meta never governs it. Its gates are that build check and the deterministic e2e tier, which runs in CI on the production build with the meta CSP enforced.
- **The theme is device-level, not account data.** It is deliberately absent from `resetAll`'s `PERSISTED_KEYS` and survives sign-out, the same standing as the language choice `ghsci_ui_language`. Server-side per-user sync is an explicit non-goal, with one exception: the app language is saved to the account too (`auth_user.ui_language`, `PATCH /api/v1/auth/me/preferences`), because generated documents and other devices need it; the browser copy only paints the first screen.
- **`static/` is not hashed**, so an updated `theme.js` sits behind Starlette's ETag/heuristic freshness for a window after deploy. Accepted: the file's contract (key, values, `system` fallback) is stable, so a stale copy paired with a new build still resolves sanely.

Surfaces that can't read the CSS tokens take the resolved theme explicitly: the MapLibre basemap (`defaultBasemapStyleFor`), the map data-layer paint builders (a `theme` parameter — the paint modules stay Svelte-free so their unit tests run in the node project), CodeMirror (a `Compartment` swap), and svelte-sonner (which gets `resolved`, never `"system"`).

## API client

**Generated contract, typed application boundary.** Contract:

- **Source of truth**: backend `openapi.json` (committed to the monorepo per `17_API_DESIGN.md`).
- **Generator**: `openapi-typescript` + a thin typed `openapi-fetch` wrapper.
  `npm run generate:api` updates `src/lib/api/schema.d.ts`.
- **Hand-written endpoint schemas and ungoverned fetches are forbidden.** Typed
  query/command factories are required application code: they own cache keys,
  enablement, cancellation, idempotency and RFC 9457 problem mapping. Bespoke
  binary payloads use the shared `apiFetch` boundary, not direct `fetch`, so
  session expiry cannot behave differently by transport.
- **Authentication rides on a cookie, so the wrapper injects no header.** The session is `HttpOnly` (`21_MULTI_USER.md`) — deliberately unreadable from JavaScript, which is exactly what makes an XSS unable to exfiltrate it. What the wrapper does own is the **401 policy**: a 401 from a normal route redirects to `/login?next=<validated app-relative path>` exactly once, while a 401 from `/api/v1/auth/*` is passed through — `/me` answering 401 means "anonymous", and redirecting on it would loop the login page against itself.
- **Errors retain both human and machine contracts.** `ApiProblemError` carries
  HTTP `status` and the complete RFC 9457 body (`code`, `context`, `request_id`
  and standard fields). Components use `problemMessage` for presentation and
  match stable `code` values only when they can offer contextual recovery.
- **Retry semantics**: queries retry a network or 5xx failure once, never retry
  cancellation or a deterministic 4xx, and propagate the TanStack abort signal
  to the transport. Mutations are not retried automatically; commands that can
  be resumed submit a stable `Idempotency-Key` owned by their command boundary.
- **Recovery**: a read that still failed is asked again until it answers, after
  1.5 s, then doubling to 30 s (5 s while a run holds the project), by the
  `refetchInterval` default in `lib/api/queryClient.ts`. A 4xx is not, and neither
  is a read that asks a service outside the app (`refetchInterval: false`). A
  message about a failed read uses `lastFailure`: TanStack drops the error of a
  read with no data on each new try, so `isError` alone would make it blink.

The root session gate distinguishes anonymous (`401`), authentication disabled
(`404`) and temporarily unavailable identity service (network/5xx). An identity
generation drops late `/me` responses, and every identity transition clears all
account-scoped stores plus the query cache. Sign-out is a server-confirmed
transition: a failed logout preserves the authenticated client state and offers
an actionable retry instead of pretending the HttpOnly session was removed.

### Project workspace manifest

`GET /api/v1/projects/{id}/workspace` is the lightweight capability boundary for
the Analysis workspace. It composes the existing workflow freshness projection,
phase registry, materialized layer manifest and current indicator result sets;
it does not introduce a second state store. The response distinguishes transport
failure from artifact status and provides closed vocabularies for:

- readiness and blockers;
- supported workflow phases and semantic actions;
- prepared-layer, map-indicator, city-indicator and report artifact collections;
- artifact status (`absent`, `available`, `updating`, `stale`, `failed`).

The manifest is ETag revalidated and opens the project analytical database only
when an artifact descriptor cannot be answered from the materialized projection.
An unknown project is a `404`, and an unexpected projection/storage failure is a
typed server error; neither is represented as an empty workspace. Detailed data,
tiles and workflow task rows remain separate on-demand queries enabled by the
manifest. Indicator descriptors come only from the published generation. During
a replacement, the coherent previous generation remains selectable with
`status="updating"`; a first run has no descriptors until publication. A
run that fails in part publishes what it computed; one that computed nothing to
show, or was cancelled, exposes nothing.

## Live progress (polling)

There is no SSE endpoint and no `EventSource` anywhere in the app. Run and
workflow progress is polled through the TanStack query layer, with the
interval owned by each query and stopped at terminal states:

- workflow status: `lib/api/workflow.ts` — `refetchInterval` while a phase is
  running, `false` once terminal;
- layers manifest during a run: `lib/api/layers.ts` — poll until the archive
  set settles;
- analysis freshness: `lib/api/analysis.ts` — same pattern;
- the admin usage sweep: `lib/admin/usersData.svelte.ts` — 2 s while
  `running`, off otherwise.

When a phase of a run ends, `refreshAfterPhases` (`lib/api/afterPhase.svelte.ts`,
mounted once by the top bar) reads the project's data again. Pages do not
invalidate it themselves; new project data a run can change is added there.

Conventions: polling lives in the query factory (never a bare `setInterval`
in a component); a query that can observe its own terminal state must stop
itself; anything freshly mutated invalidates the relevant `queryKeys` entry
instead of waiting for the next tick.

## Component organization

```text
src/lib/components/
  ui/                     # primitives (button, input, dialog, legend, dropzone, ...)
  map/ layers/ results/   # MapLibre shell, layer catalog + paint, results map + chart
  analysis/               # analysis side panel, indicator list, areas, downloads
  config/ settings/       # schema-driven config forms and settings surfaces
  region/ population/ osm/ gtfs/ network/ country/  # per-source editors
  indicators/ preferences/ project/ workflow/ onboarding/ nav/ auth/ admin/ widgets/
```

Conventions:
- **One responsibility per component.** No god components.
- **Props are typed.** No `any`; no untyped slots.
- **Snippets over slots** (Svelte 5).
- **Composition over inheritance.** Primitives compose into domain components; domain components compose into page sections.
- **Storybook is deferred** to v2; there are no `*.stories.*` files — components are exercised by browser-mode Vitest suites next to their sources.

**Reusable file upload (`lib/components/ui/file-dropzone/`).** A container/presentational pair,
both region-agnostic so any feature reuses them: **`FileDropzone`** — a presentational primitive
(native `<input type=file>` + HTML5 drag-drop, client-side type/size validation, a11y) that emits a
`File`; **`FileUploadField`** — composes it with the upload call (`lib/api/uploads.ts`), owns the
`idle → uploading → uploaded → error` state, and emits the stored server `path`. Its constraints
come from the backend profile (`uploadProfilesQuery`), so client limits can't drift from what the
server enforces. The **region "file" kind** is the first consumer
(`<FileUploadField kind="region_boundary" …/>`); population raster / GTFS zip / config import reuse
it unchanged.

**The study-area picker (`lib/components/region/`).** The second worked example of the same
split, and the one that shows where the seam falls when a surface is bigger than one component.
`PlaceSearch` owns a debounced query and a candidate list; `RegionMethods` owns the disclosure
row and the upload / coordinate / paste panels; `RegionMap` mounts the shared `MapPreview` with
the terra-draw toolbar (`RegionDrawControl`) switched on; `RegionFacts` is pure presentation
over a region summary. `RegionEditor`
is layout — it holds no draft state, and every child hands a finished region up to the page,
which owns the single function that applies one. Two rules came out of building it, both worth
copying:

- **One map for the project pages.** The Overview and Analysis share one live map: `MapStage`,
  mounted by the root layout, moves it into the open page's `StagedMap` and keeps it, unseen,
  between pages. So a change of page never builds a map again behind its curtain. Another
  project, or a map that failed, gets a new one. A page's second map is a plain `BaseMap`.
- **A page is read before it is shown.** The root layout's `onNavigate` holds a move until what the
  next page draws first is in the query cache (`warmPage`, `lib/nav/warm.ts`), two seconds at most. A move
  to another project also reads its draft, which the project layout opens in the frame the page appears
  (`projectStore.standBy` / `openStanding`). SvelteKit does not check for a newer move after `onNavigate`,
  so an overtaken one never resolves. A page that reads something new to draw itself adds that read's
  `…Options` to `warmPage`, or it shows its loading state on every visit.
- **One map shell.** Every map is `BaseMap` (svelte-maplibre-gl), so theme following, error
  handling, the reveal curtain and the camera behave the same everywhere. `MapPreview` is the
  deferred study-area map built on it: MapLibre stays out of the overview, data and region
  pages' initial bundles. A deferred component passes props down, not bindings up, so the
  draw tool, which needs the live map, is a `draw` prop inside `MapPreview` rather than a
  sibling bound to it.
- **One loading sign.** `LoadingState` says what is loading: `page` for a page on its way, `inline`
  for a row, `over` for content that stays in view (`BaseMap`'s `waiting` for a map). It appears after
  0.5 s; over content it then stays at least 0.4 s, so nothing blinks. A pressed button takes `loading`
  and shows the ring at once. `Skeleton` holds the shape of what comes, `Progress` a known share of it.
- **No mirrored state.** A component that copies store values into local `$state` has to be
  re-seeded whenever the store changes underneath it, and that re-seeding is what the old
  editor's `untrack` guard existed to paper over. Controlled values plus a commit callback
  (`ui/slider`'s `onValueCommit`, the panels' explicit buttons) remove the class.

## Settings sections + schema-driven forms

Config authoring is **modular**: the project config is edited through a registry of **settings sections** (`src/lib/settings/sections.ts`), each `{ slug, label }` mapped to a route under `settings/<slug>/` and a `ConfigSection` editor. **Adding a section = one registry entry + one editor**. The shipped sections are **General**, **Region**, **Aggregation** (the analysis lattice), **Population**, **OSM Data**, **Street Network** (travel-mode profile + origin model + topology), **Open space**, **Public transport** (GTFS), **Indicators** (per-indicator overrides + disable), **Config (YAML)** (annotated import/export) and **Maintenance**. Open space is one of the schema-driven ones (`<ConfigForm section="open_space" />`); the remaining accessibility-pipeline knobs (`sample_points`/`poi`) round-trip through the store and the YAML editor but have no dedicated editor page yet. The settings shell renders the nav from the registry; each editor binds its slice of `projectStore.config` and rides the store's autosave. No monolithic config form, and **no per-tab save button** — Region was the one exception, with an `Update` button that also did the geocoding, and it no longer is. Where a change is expensive enough to want a second look, the answer is a gesture that already IS a choice plus a way back (the study-area picker applies on selection and offers Restore), not a form the user must remember to submit.

The dashboard exposes a **single Settings entry point** (one button, the standard `Settings` gear icon from shadcn-svelte's bundled `@lucide/svelte` set) that routes into the settings shell — the registry-driven **section nav inside the shell** is how sections are reached. So adding a section never adds buttons or chrome anywhere else.

Section editors come in two flavours:

1. **Custom widgets** for sections that need bespoke UX — the study-area picker is the largest: a search field over a geocoder, a live map preview, and drawing, none of which a generated form can express.
2. **Schema-driven forms** — generated from the typed config model's JSON Schema (Pydantic v2 `model_json_schema()` → form) for plain sections. Per `04_CONFIGURATION_MANAGEMENT.md`, a **form ⇄ YAML editor** toggle presents two equivalent views over the same draft document (the YAML editor validates/autocompletes against the same schema). This surface (SJSF + CodeMirror + `codemirror-json-schema`) is a **later slice**; the commitment is **forms are generated from typed schemas**, not a specific library.

**Scenario authoring** reuses the same schema-driven generation for declaring scenario deltas.

## Map and charts

**Maps** (`MapLibre GL`):
- Vector tiles come from one of two routes, and each layers-manifest entry names which (`tile_url_template` or `pmtiles_url`): the dynamic `/api/v1/projects/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt`, versioned by `?v=<generation>` and cached per generation, or a layer's built **PMTiles** archive at `/api/v1/projects/{project_id}/tile-archives/{type_slug}.pmtiles`, which the browser range-reads through the [`pmtiles://`](https://docs.protomaps.com/pmtiles/maplibre) MapLibre protocol.
- An input layer's manifest entry says how it is drawn (`transport`): from GeoJSON up to `GEOJSON_MAX_FEATURES` (15,000, `layer_registry.py`), from tiles above it. A GeoJSON layer's source is given the entry's `geojson_url`, not its features: MapLibre's worker fetches, parses and tiles it, so the page never holds the collection (`GeoJsonLayer.svelte`). The worker's request is same-origin, so it carries the session cookie and the browser's HTTP cache (the route's ETag, the versioned URL's immutable `Cache-Control`); a dropped connection or a 5xx is asked for once more, as every query is. The region alone is still fetched by the page, which frames the map with it.
- A map request the server refuses reaches `BaseMap` as a MapLibre error: a 401, from a GeoJSON layer or a tile, sends the reader to sign in through the API client's own policy (`applyAuthStatus`); any other refusal says which layer could not be loaded.
- On first draw the layers stack in `ManifestLayers`' order, by `z_index`, with the indicator surface above them, whichever transport. A GeoJSON layer used to be added when its download finished, which could put it above the surface; a layer turned on later is added on top, as before.
- What loading a large GeoJSON layer still costs the main thread is MapLibre's, measured with the 15,000-polygon fixture on a 4-vCPU runner without a GPU (Chromium 141). Its worker sends the parsed collection, and then each tile, back to the main thread: 97–232 ms per message. Without a GPU, each map frame also waits at commit for the GPU process: 52–55 ms with no layer drawn (911×585 canvas), 250–800 ms with this layer. The app's own scripts stay under 50 ms (`map-load.spec.ts`); before, the page's own parse was one 570–830 ms task. No main-thread task over 50 ms at all while such a layer loads is follow-up work, by one of two routes: a lower GeoJSON threshold (about 5,000) once dynamic tiles carry the card fields (today `id` and `name` only) in both engines, or the timing judged on a runner with a GPU.
- The manifest names a layer by `id` (`population`, `heat_lst`, ...); `type_slug` is the feature type of its data, which several layers can share, and the data URLs use it. Panel rows, visibility and the saved surface key by `id`. Every lattice is a **value raster** ([ADR 0027](../adr/0027-rasters-are-served-as-value-tiles.md)): grid indicators, Population and the satellite composites draw through one component, `ValueRasterLayer.svelte`. It reads the raster's TileJSON (`raster_url`, `useRasterTileJson`: one fetch shared by the layer, its legend and its hover, whose answer is always the current URL's) and gives MapLibre a `raster-dem` source with custom encoding (`redFactor` 65536, `greenFactor` 256, `blueFactor` 1, `baseShift` 0, so the decoded "elevation" is the integer code) and a `color-relief` layer with `resampling: 'nearest'`. Its colour is the scale's classes as constant runs over codes (`classRunStops`, `lib/map/valueRaster.ts`), clipped to `[1, 2²⁴ − 1]`; code 0 and values under a display floor are transparent, and a recolour is a paint change, never a request. The tile template is made absolute with the page's origin, so tiles carry the session cookie as every same-origin request does. Source and layer are keyed by the TileJSON URL, which names the raster's file: another result set or a rerun is another URL, so a new source and layer, and old tiles are never painted under new stops. Population, the composites and the six stored heat inputs are input layers (`RasterInputLayer.svelte`), classed on the TileJSON's percentiles with the reader's palette and drawn before a mark mounted first in the map (`UNDER_VECTORS`), so they sit under every line, point and result; `RasterLegend` keys them in the layer's row.
- Of the layers that paint the whole city (`surface` in the manifest: Population, the five satellite bands and the six stored heat inputs) only one is drawn, the one switched on last (`layers/surfaces.ts`; remembered per project). The layer panel groups layers by `theme` and opens a legend only for the surface that shows, so for none under a result on the map.
- MapLibre's stylesheet travels with the map, in its chunk (`maplibreStyles.ts`), and is written into the document when the first map loads; a page without a map never downloads it.
- Indicator results paint the grid through the same component: the selected result set's `raster_url` (from the workspace's map indicators), classed by a scale the browser computes from the result set's `?format=summary` (`resultsController.svelte.ts`), and placed under a `result-surface` mark so a new raster never covers the areas or the boundary. A result set with no raster file yet shows "Not on the map yet". The browser never downloads per-cell values: the legend's counts come from `?format=classes` with the scale's own breaks, so the server counts and never classifies.
- A metric switch keeps the painted frame, dimmed, until the new metric's summary is in; then the new raster replaces it and its tiles stream in. There is one source, not two: a switch can show the cells filling in, never the old values under the new legend.
- The indicator picker groups the catalog's per-grain slugs into **metric families** (via `GET /api/v1/catalog/metrics`); the map paints a family's grid member.
- The results map's attribution control credits the project's data before the basemap style's own credits: `GET /api/v1/projects/{project_id}/attribution`, the server's one attribution registry, which the report and the downloads print too (`13_REPORTS.md`), keyed by the published generation. MapLibre writes attributions as HTML, so `creditHtml` (`lib/api/attribution.ts`) escapes every word, which come from a project's settings and a public feed catalogue, and links only https addresses.
- Hovering a feature shows its layer's card: for a result cell, the metric and its value (`MapHover.svelte`, `featureHover.svelte.ts`). MapLibre cannot hit-test a raster, so a value raster joins the one hover controller as a placed layer (`HoverLayer.at`), in draw order with the hit-tested ones: proj4js projects the pointer into the lattice's CRS and the geotransform gives the cell, whose outline `MapHover` draws; the value is the code at the cell's centre in the `maxzoom` tile, where a pixel is at most a quarter of a cell (`lib/map/rasterHover.ts`: fetched once, decoded with `createImageBitmap`, the last 16 kept). A read whose tile is not decoded yet answers nothing and hit-tests again once it is. That second look does not wait for the map's `idle`, which never comes while any tile in view hangs. A raster joins as soon as it is to be shown, before its TileJSON is in, so a read waits for it instead of taking what is under it; hidden, or with no TileJSON to be had, it leaves and its card closes. A value that could not be loaded is said in a card where it was asked for, in place of the hover card of what is under it. A click or tap pins the card until Escape, its close button or a click on nothing; a pinned card is read out through a polite live region, and says its value is being updated once its layer is no longer the one shown (a rerun, another metric). There is no lineage popup.
- The map is a Tab stop. MapLibre's keyboard handler pans (arrows) and zooms (+ and −), its `NavigationControl` adds zoom and compass buttons beside the credit, and Enter reads the feature at the centre of the view, which a crosshair marks while the map has keyboard focus: the keyboard's click, through the same hit-test and the same live region.
- The legend (`GraduatedLegendImplementation.svelte`), on Analysis and the Overview, is one bar of the scale's colours with its limits under it, below a short title with the unit, on an opaque card. The table of the classes opens on demand and starts closed at every width: each range, low to high, with its share of the squares and of the residents (`legendClasses`, from `?format=classes`, or from an access view's own `classes`). For the user's areas it counts the areas instead. Closed, the table stays in the accessibility tree.
- The Analysis page composes controllers from `src/lib/analysis/`, each made once at init: results (the metric chosen and the frame painted), areas (`areasController.svelte.ts`: the measure the user's areas are read by, and what the map and the list draw), access (`accessController.svelte.ts`: the walking distance), layers and the workflow. The server says which indicators have an access view and by which destination (`access_key`), and which area figure a project reported by its areas opens on (`opens_areas`), both from `api/access_metric.py`, so no page takes a slug apart.
- An access metric is read in one of two views, the share within a distance or the walking distance itself; the page's address keeps the second (`view=distance`). Both read `/access/{key}/view` through the query cache, keyed by project, destination, published result set, areas, view, distance (none for the walking distance) and the class limits the squares are counted at: a new run or another destination never shows an old answer, and while another view or distance is read the last map stays. `localStorage` holds only the distance chosen. The walking distance is drawn from two rasters: its values, and under them the squares whose walk is past the search, which have no value, in the last class's colour (`mapRasters`, `choropleth/walking.ts`). At the published distance the map keeps the published raster, which has the same squares (`test_view_raster_blocks_like_the_published_map`). New rasters take the map once their tiles are in, or after 2.5 s (`async/rasterReady.svelte.ts`).
- A metric whose city figure is an average over residents shows how those residents are spread over its values, in the rounded bar at the top of the map where an access metric has its threshold (`MetricDistribution.svelte` in `MapControlBar.svelte`). The server says which metrics have one (`distribution` on the workspace's map indicators, `api/metric_distribution.py`), so no page names a metric. The headline is the published figure from `/city-summary`; the bars count the people of whole squares, from `?format=classes` at round, equal steps (`choropleth/distribution.ts`), in the colours the map paints. An area measure, a hidden surface or a failed indicator shows none.
- Map colours come from one file, `src/ghsci/colours.json`, through `#lib/colours`; the report reads the same file ([ADR 0031](../adr/0031-one-file-of-map-colours.md)). A map takes the scale of what it shows, in five classes (a walking distance in up to six, on the Overview and Analysis only), the same on the Overview, on Analysis and in print: the reader cannot pick others ([ADR 0032](../adr/0032-one-set-of-classes-per-map.md)). Every scale runs from light to dark, so darker means more on both basemaps and colour-blind readers can order the classes. A new metric needs no colour of its own: it takes its topic's scale, or a line in that file.
- Scenarios are not on the map yet. The tile routes take a `scenario_id` and serve the scenario's resolved view through the repository overlay, but no page sends one.

**Charts**:
- v1: comparison bars (baseline vs scenario), spatial-distribution figures (per `13_REPORTS.md`). The per-indicator histogram shipped in June 2026 and was removed in September 2026: two-spike access scores and quantile-sample artefacts made it misleading — see `reports/map-values-tab-removal-study-2026-09-07.md`.
- **D3 primitives only** — bespoke charts composed from D3 scales/shapes; no off-the-shelf chart library (no Chart.js).

## Internationalization (i18n)

GHSCI is a Global Observatory tool — multilingual is a real requirement, not a nice-to-have.

Two layers of i18n:

1. **UI strings** (button labels, error messages, table headers) — handled at the SvelteKit layer by Paraglide.
2. **Indicator / report content** (units, indicator names, long-form descriptions) — handled at the backend layer by `ghsci.i18n` (`src/ghsci/i18n/messages/<tag>.json`, see `13_REPORTS.md`). Its files use the same inlang message format as `messages/en.json`, so they can join this inlang project (`pathPattern` accepts a list) when the UI and a report first share a string; until then they stay out of the UI build. The frontend reads the localized strings from the catalog API responses.

Paraglide is implemented: `messages/en.json` is source and `#lib/paraglide` is
generated output. English is currently the only locale. Migration is incremental:
any user-facing string in a file being changed moves into the catalog. A future
second locale reuses the same message identifiers; it does not introduce another
i18n runtime. The root shell synchronizes the document's `lang` and `dir` from
Paraglide, and shared number/date/collation helpers use that same application
locale rather than the browser's unrelated operating-system default.

Which languages exist is one list, `src/ghsci/i18n/languages.json`, read by the
server and the web build alike. Each language is `stable`, `beta` (high-priority
strings reviewed) or `preview` (unreviewed drafts, offered only where the
deployment lists them in `i18n.preview_languages`, never picked from the
browser). `GET /api/v1/catalog/languages` serves the ones a user may choose,
each named in its own language. The server matches an `Accept-Language` header
with `ghsci.i18n.languages.negotiate`: likely subtags, then CLDR parents, so
`es-MX` finds `es-419` and `zh-TW` finds `zh-Hant`.

The app picks its language in this order (`#lib/i18n/locale.ts`, two custom
Paraglide strategies): the user's choice (`ghsci_ui_language` on the device,
adopted from the account by `authStore`), then the browser's languages matched
against the **released** ones only, then English. Neither strategy stores what
it resolved, so "follow the browser" stays live instead of freezing into a
choice on the first visit. The build inlines `languages.json` and refuses one
that disagrees with `project.inlang/settings.json`. Every API request carries
`Accept-Language` with the app's language.

The user chooses in Preferences › Language: one native select listing
`/catalog/languages` in their own words, "Use browser language" first, and
"· Beta" or "· Preview" on a language not fully reviewed. A choice is saved to
the account when signed in (`authStore.saveLanguage`) and on the device always
(`chooseLanguage`), then the page reloads into it. A new project's report starts
in its creator's language (`projectStore.create`), and the Report menu lists the
viewer's language first.

**Moving text into messages** goes one screen at a time. Spanish started with a
pilot slice: the top bar, Preferences, the Overview's city profile and project-card
actions, the Analysis tool names, legend and map chip, and the Download panel,
with the API's own words (`src/ghsci/i18n/app/es.json`). Every Spanish string is
a `draft` until a native speaker approves it, and a workstation offers the
preview through `.env.example`. A label defined at module level (a registry
entry, a palette name) is a getter that calls the message, so it resolves when
read, after the app's language is known, rather than when the module loads. A
count goes through an inlang plural (`download_button`), never `n === 1 ? … : …`.

**Keeping the catalogue whole.** Five checks, all in CI, and one rule:

- **No new hard-coded text.** `eslint-rules/no-raw-text.js` flags words written
  straight into a template or into a shown attribute (`title`, `aria-label`,
  `placeholder`, `alt`, …). The strings that predate it are frozen in
  `eslint-suppressions.json` (ESLint bulk suppressions), so only new text has to
  be a message. Migrating a file's strings leaves stale entries, which ESLint
  refuses until `npx eslint --prune-suppressions` drops them: the count only
  goes down.
- **A sound catalogue.** `scripts/i18n.mjs` (`npm run i18n` prints each
  language's coverage) checks that every translation translates an English
  message and keeps its placeholders, that no English message is unused, and
  that the status `languages.json` declares is one the reviews support. Every
  `messages/*.json` stays sorted by key (`npm run i18n -- --sort` fixes it), so
  messages added by two parallel pull requests land in different places
  instead of both at the end of the file, where they conflict.
- **No leftovers on the migrated screens.** The lint rule cannot see English
  held in script code (readiness hints, labels built in TypeScript). A browser
  test renders every Settings page in a pseudo-language (each message in
  `⟦markers⟧`, project data and the server's translated words too) and fails
  on any visible text left without them. Settings has none. The
  pseudo-language exists only in that test, because Paraglide compiles every
  locale into each message function, so a real locale would ship.
- **No message looked up by key.** `m[key]` with a key known only at run time
  makes the bundler keep every message, in every language, on that page; hold
  the message function instead (`label: m.step_general`).
- **Review per string.** A translation's approval lives beside it, in
  `messages/<tag>.review.json` (`approved` or `draft`; no entry is a draft).
  A language may be `beta` with 80% of the English messages approved and
  `stable` with all of them. Drafts, including machine translations, never count.
  A reviewer works in one spreadsheet of both catalogues, web and server:
  `python scripts/translation_sheet.py export es > es.csv`, then correct the
  translations, set `approved`, and `import es es.csv` writes them and the review
  files back (it refuses a row whose English changed since the export).
- **The API's own words** (indicator names, units, topics, layer names, the
  region preview's grid warning, the titles and details of the errors a reader
  meets, and the field labels of the configuration sections Settings draws as a
  form from the schema) translate by key in `src/ghsci/i18n/app/<tag>.json`,
  reviewed the same way in `app/<tag>.review.json`; English stays in the Python
  code that owns it, and numbers inside them follow the reader's language
  (`vocabulary.number`). `tests/unit/test_app_vocabulary.py` checks their keys,
  placeholders and the declared status.

Domain terms and their approved translations are kept in
`src/ghsci/i18n/glossary.csv`, shared with the report; the Spanish column is
seeded from the report's validated catalogue.

## Accessibility

**WCAG 2.2 AA target.** Specific commitments:

- All interactive elements keyboard-accessible.
- Visible focus indicators on every focusable element.
- Focus rings are `outline-hidden` plus a ring, never `outline-none`: in forced
  colours a ring (a box-shadow) disappears and only the outline remains.
  `ghsci/no-outline-none` keeps our own class tokens from using `outline-none`,
  and `scripts/css-guards.test.mjs` does the same for every `src/**/*.css`
  stylesheet; `app.css` draws an `!important` `Highlight` outline on
  `:focus-visible` in forced colours, which wins regardless of specificity or
  source order and covers third-party markup (MapLibre, svelte-sonner) too.
- Color contrast ≥ 4.5:1 for body text (Tailwind palette tested).
- ARIA roles on custom components; landmark regions on layouts.
- The application shell owns one main landmark and a first-focus skip link;
  nested pages do not create competing main landmarks. One `<h1>` per view
  (visually hidden where the design has no title) and no skipped heading
  levels. `ghsci/main-landmark-in-shell-only` keeps `<main>` in the shell
  layouts; every e2e journey also runs axe's page-structure rules
  (`STRUCTURE_RULES` in `tests/e2e/deterministic/fixtures.ts`).
- Forms have associated `<label>` elements and inline error messages announced via `aria-live`.
- Run progress updates announced via `aria-live="polite"` for screen readers.
- The results map reads without a pointer or sight: Enter on the focused map
  reads the feature at its centre into a live region, and the legend is a table
  of each class's range, cells and share of the people (see Map and charts).
  Whole result sets download from the keyboard-operated Download tool. The
  basemap's own labels have no text alternative.
- The accessibility statement (`/accessibility`, public like `/login`) follows
  the EU model statement for EN 301 549. Update its non-compliances, method and
  date with any change that adds or fixes a barrier.
- Reduced-motion preference honored (no animations beyond fades).
- Every deterministic product journey runs `@axe-core/playwright`; every
  automated WCAG 2 A/AA finding fails CI. Keyboard flow, focus order and visual
  contrast still require targeted assertions or manual review because an
  automated scanner cannot prove them.
- In forced colours, state never rests on a background alone: status dots and
  progress segments map to system colours in their shared class tables,
  selected options get `Highlight` from one rule in `app.css`, and the MFA QR
  code opts out (`forced-color-adjust: none`) because its colours are the
  information.
- Font sizes are rem, never px (`ghsci/no-px-font-size`, `scripts/css-guards.test.mjs`);
  the smallest size is `text-2xs` (0.6875rem, 11 px at default).
- Every `<th>` has `scope` and every `<table>` a name — `<caption>`, `aria-label`
  or `aria-labelledby` (`ghsci/table-semantics`).

## Build and deployment

- **`@sveltejs/adapter-static` build** (`vite.config.ts`), output flat in `svelte/build/` with a generated `index.html`. Client-only SPA (`ssr=false`), so `fallback` is what makes deep links work: any unmatched path returns the shell and the client router takes over.
- **One web-serving process** (per `16_SECURITY_AND_DEPLOYMENT.md` / `docs/DEPLOY.md`): FastAPI serves the build through `app.frontend()`, which is checked only after every API route misses. There is no Node server — the app is client-only, so the one it used to run did nothing but proxy `/api` back to the same uvicorn.
- **One origin ⇒ no CORS.** Client code uses relative `/api/...`, so nothing changes moving local → remote. `CorsSettings.allow_origins` ships empty.
- **Asset paths** are relative; the frontend has no hardcoded hostnames. The single external runtime origin is `https://tiles.openfreemap.org` (basemap style, tiles, glyphs, sprites), enumerated in the CSP.
- **No pull request grows a route by more than 15 KiB** of initial graph (Brotli) over its merge base without a reviewed approval, enforced by `scripts/bundle-budget.mjs`; every route's size is reported on every run, and size never blocks a deploy ([`26_FRONTEND_PERFORMANCE.md`](26_FRONTEND_PERFORMANCE.md#budgets)).
- **Precompression is not optional.** `precompress: true` produces the `.gz`/`.br` nginx serves via `gzip_static`; without it every cold load ships 2954 KiB instead of 885 KiB, and nothing fails.
- **Hashed assets outlive their release.** `switch.sh` publishes `_app/immutable/**` into a shared, verified, append-only store before the release symlink flips, so a tab holding the previous shell can still load its chunks. See `docs/DEPLOY.md`.
- **Build artifacts** build from source (`npm run build`); nginx terminates HTTPS in front of uvicorn when exposed.

## Frontend testing strategy

**Four tiers**, complementary to the backend's six-tier model in `15_TESTING.md`:

| Tier | Scope | Tools | When |
|---|---|---|---|
| Component unit | One component, mocked dependencies | Vitest, browser mode (`@vitest/browser-playwright`) | Every commit |
| Component integration | Component tree over mocked fetch/query layers (no MSW) | Vitest, browser mode | Every commit |
| Deterministic journey | Production Svelte routes over frozen, OpenAPI-shaped artifact states | Playwright (`npm run test:e2e`) + axe + browser performance capture | Every frontend CI run |
| Live end-to-end | Full app against a running backend + an analysed project | Playwright (`npm run test:e2e:live`, `make test-web-e2e`) | On demand: locally against dev, or remotely via `GHSCI_E2E_BASE_URL` (needs a dedicated e2e account on an auth-enforced host) |

End-to-end tests cover the user-visible counterparts of the backend's apply smoke test (Tier 5 of `15_TESTING.md`):
- Apply a project config; watch polled progress reach `succeeded`; navigate to results.
- Define a scenario; apply it; view the comparison.
- Render a report; download the PDF.

This tier exists to catch what the component tiers structurally cannot: they stub
the map and never produce real CSS. Everything it asserts is a defect that shipped
past svelte-check, eslint, `npm run build` and the whole component suite —
Tailwind emitting nothing for `routes/projects/[project_id]/**` (v4 reads the
brackets as glob syntax) so the map got zero width; a CSP violation from a
dependency fetching a stylesheet off a CDN; a route load firing a mutation.

The live tier runs **serially**: every test mounts a MapLibre map, and parallel workers
exhaust headless Chromium's WebGL context limit, which presents as a missing
canvas rather than as contention.

The live tier reads a project that has already been analysed rather than seeding a fixture —
the defects it guards only appear against real geometry and real values — and
fails when the API or such a project is absent. The deterministic tier covers a
twelve-state artifact matrix, replaces only the HTTP boundary and external
basemap, and fails on any skipped journey. Each run attaches the complete axe
result plus navigation, LCP, CLS, long-task, resource-count and DOM-size evidence.

## Project structure (current)

```text
svelte/
  src/
    app.html
    app.css                        # Tailwind base + theme tokens
    routes/
      +layout.svelte / +layout.ts  # ssr = false
      +page.svelte                 # landing / project selector
      +error.svelte                # route-level error surface
      (auth)/ admin/ preferences/
      projects/[project_id]/
        analysis/ data/ settings/  # the four project destinations
    lib/
      api/                         # generated schema.d.ts + typed wrappers + query factories
      components/                  # see component organization
      stores/                      # cross-route stores (project draft, theme, prefs, onboarding)
      analysis/ choropleth/ workflow/ region/ auth/ admin/ onboarding/  # per-domain modules
      paraglide/                   # generated i18n output (messages/ is the source)
      async/ utils.ts test/
  messages/en.json                 # paraglide source catalog
  tests/e2e/                       # deterministic CI + live Playwright tiers
```

The structure grew from the workspace consolidation; there is no pending
target-tree migration.

## v1 / v2 line

| Item | v1 | v2 |
|---|---|---|
| State management | Svelte 5 runes; small cross-route stores | Same; expand only if real cross-cutting state appears |
| API client | Generated TypeScript SDK | Same |
| Live updates | TanStack Query polling (`refetchInterval`, terminal-aware) | SSE only if the server ever grows an event stream |
| Maps | MapLibre GL | Same |
| Charts library | D3 primitives only (no Chart.js) | Same |
| i18n | Paraglide, English catalog; remaining copy migrates when touched | Additional reviewed locale catalogs use the same Paraglide runtime |
| SSR | Client-only SPA (`ssr=false`) on `@sveltejs/adapter-static`; FastAPI serves the build | Still client-only. SSR would re-break the localStorage fix documented at `routes/+layout.ts` — with SSR on, pages rendered with store defaults and persisted UI state reset on every reload — and it cannot render a WebGL map anyway. |
| Authentication UI | Invite-only login, MFA and owner-scoped projects implemented | Additional identity providers remain deployment choices |
| Storybook | None | Add when component library grows past ~30 |
| Web Components export | None | Reserve if reusable components ever need to embed in third-party UIs |
| Real-time collaboration (multi-user editing scenarios) | None | Optional; CRDT layer would be a substantial addition |

## Cross-references

- [`17_API_DESIGN.md`](17_API_DESIGN.md) — the API contract this client consumes.
- [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) — run / task lifecycle the progress polling reads.
- [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md) — scenario authoring + comparison surfaces.
- [`13_REPORTS.md`](13_REPORTS.md) — report rendering; localization catalogs.
- [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md) — JSON Schema → web form pipeline.
- [`16_SECURITY_AND_DEPLOYMENT.md`](16_SECURITY_AND_DEPLOYMENT.md) — deployment posture, auth deferred items.
- [`15_TESTING.md`](15_TESTING.md) — backend testing tiers (frontend tiers are this doc).
- [`20_MIGRATION_STRATEGY.md`](20_MIGRATION_STRATEGY.md) — frontend buildout milestone placement.
