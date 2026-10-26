# Caching

GHSCI caches at three distinct levels. They have different identities and must
not be collapsed into one generic “cache”.

| Layer | Library | Scope | Persistence |
|---|---|---|---|
| **Client** | [`@tanstack/svelte-query`](https://tanstack.com/query) v6 (runes-native) | dedups + caches API reads **in-session** | in-memory |
| **Server** | [`cachelib`](https://pypi.org/project/cachelib/) (Pallets) | memoizes expensive/external work | **`FileSystemCache`** = plain pickled files in a directory (survives reload/restart) |
| **Loader artifacts** | filesystem payloads + SQLite catalog | source objects and derived artifacts | durable, cross-process |

The two layers answer different halves of "don't call the same thing twice": the client stops the
browser re-issuing an identical request within a session; the server stops the *backend* re-doing
the work (re-hitting Nominatim, re-computing geometry) across requests, clients, **and reloads**.

## Server layer — `cachelib`

`src/ghsci/caching.py` is the only custom code: `get_cache(namespace, deployment)` returns a
fail-open, namespaced `cachelib` instance per `CacheSettings`. No port, no adapters — `cachelib`
already provides the backends.

**Namespaces (v1):**

| Namespace | Backend | TTL | Why |
|---|---|---|---|
| `geocoding` | file | 7 d | Nominatim's policy **requires** caching; a reload/restart serves a resolved boundary (e.g. Turin) with **zero** upstream calls |
| `region_preview` | file | 30 d | memoizes the resolved `RegionSummary` (geometry + area) by `preview_hash` |
| `gtfs_check` | file | 6 h | one GTFS feed's facts for one study area, keyed by the feed URL and the area's geometry; a feed's trips per date (`days|{url}`), for the days route; and an added feed's full check (`full|{sha256}|{area}|{loader params}`) |
| *(default)* | memory | 1 h | any other namespace, ephemeral |

**Config** (`GHSCI_CACHE__*`, see `04_CONFIGURATION_MANAGEMENT.md`): `enabled` (global kill-switch),
`dir` (derived from `storage.data_dir` → `<data_dir>/cache`, overridable), and a per-namespace
`{backend, ttl_s, threshold}`.

**No Redis in v1.** `file`/`memory` cover the single-machine, no-Docker posture. Redis is a future
one-line config swap (a `cachelib` backend) *if* we go multi-machine — not a dependency now.

## Durable artifact cache — loader downloads + derived computations

Separate from the `cachelib` KV layer (small memoizations), loaders cache **expensive files**
through one shared primitive, `src/ghsci/loaders/_artifact_cache.py`. The runner re-runs each
loader's data path on every apply (reuse only governs ingestion-run *status*), so a cache check
must gate the expensive op **inside** the loader. The key insight: cache keys are **input
fingerprints**, so a changed input → a different key → a miss → a rebuild. Invalidation is correct
by construction; no per-loader hand-enumeration of params (the bug that made the old network cache
output-addressed and rebuild-every-time).

`get_or_build_cached(...)` is the production primitive. Payloads remain normal
files, while `<data_dir>/global.sqlite` stores manifests, member SHA-256 and
sizes, source validators, and renewable build leases. A hit verifies the
manifest and sizes; a periodic full SHA-256 check detects same-size corruption.
A miss builds and fsyncs a private staging directory, verifies every declared
member, renames it to a new immutable generation, then changes the active
generation pointer in one SQLite transaction. Readers therefore see either the
old complete generation or the new complete generation—never an in-place partial
replacement. A crashed builder's lease expires; orphan staging/unpublished
generations and retired generations are collected after a 24-hour reader grace.

SQLite is used **only for cache/workflow control metadata**. Spatial features,
observations and analytical queries remain in DuckDB.

Two tiers are chosen by artifact nature (`durable_base(ctx, ns, tier=…)`):

| Tier | What | Location | Key | Examples |
|---|---|---|---|---|
| **1 — source downloads** | bytes fetched from an external provider, identified by their **source** (project-independent) | `cache.dir/<ns>` (**cross-project** — one download serves every project in that region) | source identity | OSM region extract (`cache.dir/osm`, key = `extract_id`+upstream md5); population (`cache.dir/population` — the WorldPop country file and the AOI clip are separate artifacts, so the ~90 MB country download is reused across region tweaks; GHSL tiles are staging intermediates of the clip artifact, discarded after the mosaic); GTFS feed zips (`cache.dir/gtfs/<provider>`, identity-addressed by provider + feed id + the server-resolved download URL, also recorded in the manifest) |
| **2 — derived computations** | outputs of running code over inputs, identified by their **inputs** (project-dependent) | `artifact_dir/<ns>` (**per-project**) | `ctx.input_fingerprint` (= the runner idempotency material: params + upstream identity + source content + the loaders' code identity), **catalog identity additionally project-scoped** by `get_or_build_cached` — a content key alone would make two projects with identical inputs fight over one catalog row | OSM parse (`…/osm/standardized`), network graph (`…/network/graph`), GTFS stats (`…/gtfs/stats`) |

`LoaderContext` carries both durable roots (`cache_dir`, `artifact_dir`) plus the per-loader
`input_fingerprint` and the `force_refresh` flag — all threaded by the runner. When a durable root
is absent (legacy callers / tests), the tier falls back to per-run scratch (recompute each run,
never fail).

Every Tier-1 byte goes through the leased SQLite catalog (`get_or_build_cached_at`) —
OSM, population and GTFS alike — so the shared-cache budget, GC and integrity
verification cover all of it. The population/GTFS fetchers run in
`resolve_runtime_params`, before `LoaderContext` exists, so the catalog binding
reaches them as declared params (`fetch_cache_catalog_path`, `fetch_cache_enabled`)
injected by the resolver. **Upgrade note:** bare `worldpop_*.tif` / `ghsl_*` /
`<feed>_<sha12>.zip` files written by earlier releases directly under
`cache.dir/population` and `cache.dir/gtfs` are orphans — outside the budget and
never read again. Delete them once; the next apply re-downloads into the catalog.

### Source policy is not recomputation policy

Workflow requests carry an explicit `source_update_mode`:

| Mode | Meaning |
|---|---|
| `use_available` | Recompute from the source snapshot already pinned in the catalog. No OSM metadata request and no payload download on a healthy hit. This is the normal Run again / single-phase behavior. |
| `check_for_updates` | Revalidate upstream identity. OSM checks the selected extract's small MD5/HTTP validator and downloads only when it changed. Providers without reliable validators (currently GTFS/population) fetch a candidate and let its content hash decide whether downstream work changed. |
| `force_redownload` | Ignore healthy payload hits and rebuild every affected artifact. Reserved for recovery/diagnostics rather than the normal UI path. |

Recomputation is a separate `recompute_policy` (`if_changed` or `always`). Source
policy is operational and is not part of project configuration.

The OSM source selector is the AOI plus provider preference. The catalog records
the chosen extract id, URL and upstream validator. Therefore daily Geofabrik
publication timestamps do not cause a normal recomputation to contact the
network or create another 500+ MB cache entry. A deliberate update check changes
the artifact key only if the upstream validator changes.

Clearing downloads through `DELETE /api/v1/system/cache` removes Tier-1 files
and their source/catalog rows together. The global `cache.enabled=false` switch
disables loader reuse as well as small server caches; builds fall back to scratch.

### Pinned snapshots outlive their extract

A project's source pin (`cache_project_sources`) records the snapshot identity
(`identity_sha256`: OSM extract id and validator) and, since the run that wrote
it, the raw SHA-256 of the bytes that identity resolved to (`content_sha256`).
LRU retention evicts the extract like any other Tier-1 payload and keeps the
pin. Geofabrik replaces a region's file under one URL every day, so a rerun of a
pinned project then cannot download its extract again: the URL serves a newer
one. It reruns from what it derived instead. The OSM loader resolves the pin's
raw SHA-256, finds the clipped PBF cut from those bytes in the project's Tier-2
tree, proves it by the recorded digests (catalog member digest, manifest, the
raw SHA-256 the manifest names) rather than by path or name, and reads that clip
and the GeoParquet parsed from it. The project reads exactly the bytes it read
before, with no download. With nothing of the extract left (an extract too
small to be clipped, a region that changed, or a clip past the project's own
retention), the run fails as `osm_newer_extract_available` and asks for a source
update check, which moves the project to the newer extract on purpose. A
download for a pinned identity accepts only the pinned bytes, so the newer file
never lands under the old key; an MD5 mismatch the sidecar does not explain is
reported as damage in transit, which a rerun can fix. An unpinned
source resolves and downloads exactly as before.

**Retained payloads.** The view `cache_retained_artifacts` lists the cached
artifacts holding bytes some pin names (`CacheCatalogRepository.list_retained_artifacts`).
It is derived from the pins, so it follows a project to its newer extract and
drops a deleted project's. Nothing archives payloads yet: a backup of
`global.sqlite` carries the pins and the catalog, but no file under `cache.dir`.
An archiver should:

- copy each retained artifact's generation directory (its member files and
  `.ghsci-cache-manifest.json`) while it is listed, keyed by member SHA-256, so
  identical bytes held by two artifacts are stored once;
- keep every archived payload whose SHA-256 a pin still names
  (`SELECT DISTINCT content_sha256 FROM cache_project_sources`), whether or not
  it is still cached: an evicted artifact has no catalog row, but its pin keeps
  the digest;
- restore by putting the generation directory back at its `landing_path`. The
  next fetch adopts it after re-hashing every member against its manifest
  (`ArtifactCache._adopt_orphan_generation`), with no download.

## Production properties (what keeps a cache from biting)

- **Repair on read** — missing manifests, missing members, size drift, or failed
  periodic SHA verification mark an artifact corrupt and rebuild it under a lease.
- **Cross-process single flight** — SQLite leases with heartbeat/expiry prevent
  two project workers downloading or deriving the same artifact simultaneously.
- **Single-flight** — geocoding misses resolve under the geocoder's request lock with a
  double-checked cache read, so N concurrent identical misses make **one** upstream call (a
  stampede would breach the 1 req/s cap and get us banned).
- **Stale-after-deploy** — keys carry a schema version (`geocoding:v1:…`, `region_preview:v1:…`);
  bump it when geocode-parse or geometry logic changes so old entries are ignored, not served.
  Derived loader artifacts and computed results need no bump: their keys hold the code identity
  of what computes them, each module hashed as its syntax tree without its docstrings, so an edit
  to that code rebuilds them and an edit to a docstring or a comment does not. An indicator that
  reads another one is keyed on the values that one stored, so it is not rebuilt when its upstream
  recomputes to the same values (`12_ORCHESTRATION.md`, "Idempotency at task dispatch").
- **Errors aren't cached** — only successful results; transient failures propagate so a retry can
  succeed.
- **Disk hygiene** — small cachelib namespaces use TTL/LRU thresholds. Loader
  staging is bounded by orphan cleanup. Catalog-managed Tier-1 payloads are
  LRU-pruned at safe process startup to `cache.loader_max_bytes` (20 GiB by
  default), are visible in Admin › System, and can be safely cleared
  while no workflow is live.
- **Stored as dicts** (`model_dump`), rebuilt on read — a model refactor that no longer validates
  is treated as a miss, not a crash.

## Nominatim compliance checklist

The public endpoint's [usage policy](https://operations.osmfoundation.org/policies/nominatim/) is
binding. We satisfy it via: **result caching** (this doc), **≤1 req/s** throttle, a **descriptive
User-Agent** (`GHSCI_GEOCODING__USER_AGENT`), **retry/backoff** honouring `Retry-After`, and
**single-flight** so concurrency can't burst. *Multi-worker note:* the throttle + single-flight are
per-process; with N uvicorn workers the first concurrent miss for a key can cost up to N upstream
calls (then all workers read the shared file cache). For strict 1 req/s, run the API single-worker.

## Client layer — `@tanstack/svelte-query`

`src/lib/api/queries.ts` holds reusable factories (`regionPreviewQuery`, `projectsQuery`,
`catalogEnumsQuery`). The `QueryClient` is created **per-app-instance** in `routes/+layout.svelte`
(not a module singleton → SSR-safe); queries are gated to `browser`. The region preview uses
`staleTime: Infinity` (deterministic for a given input). Cross-reload persistence is intentionally
*not* on the client — the server file cache already provides it.

## Operations

- **Inspect:** Admin › System or the `cache_sources`,
  `cache_project_sources`, `cache_artifacts`, `cache_artifact_generations`,
  `cache_artifact_members`, and `cache_leases` tables in `global.sqlite`; the
  `cache_retained_artifacts` view lists the payloads a pin still needs.
- **Bust downloaded sources:** use the maintenance endpoint/UI so files and
  catalog rows are removed coherently.
- **Bust one logic change:** bump the namespace's `:vN:` key prefix in code.
- **Retention:** startup and 15-minute maintenance sweeps acquire the artifact
  lease, remove retired/staging generations after a 24-hour reader grace, then
  enforce the LRU limit against filesystem bytes (including manifests and
  abandoned generations), not only the active catalog member sizes.
- **Connections:** cache/source catalog SQLite handles are PID-scoped and closed
  explicitly during application shutdown; forked workers never inherit a
  reusable parent connection.

## Future work

A native osmium extraction backend may further reduce PBF preparation time. It
is deliberately not part of the current implementation: OSMnx remains the graph
semantics engine, and any future native extractor must first pass the topology
and attribute parity suite against the existing OSMnx pipeline.
