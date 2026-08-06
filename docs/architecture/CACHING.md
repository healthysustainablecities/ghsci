# Caching

GHSCI caches in **two layers, each an off-the-shelf library** — we configure them, we don't
hand-roll a cache engine.

| Layer | Library | Scope | Persistence |
|---|---|---|---|
| **Client** | [`@tanstack/svelte-query`](https://tanstack.com/query) v6 (runes-native) | dedups + caches API reads **in-session** | in-memory |
| **Server** | [`cachelib`](https://pypi.org/project/cachelib/) (Pallets) | memoizes expensive/external work | **`FileSystemCache`** = plain pickled files in a directory (survives reload/restart) |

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

`get_or_build(landing, members, build, force=…)` is the primitive: a **hit** (all `members` exist)
returns without calling `build`; a **miss** runs `build(staging)` then atomically promotes
staging → landing. Two tiers, chosen by artifact nature (`durable_base(ctx, ns, tier=…)`):

| Tier | What | Location | Key | Examples |
|---|---|---|---|---|
| **1 — source downloads** | bytes fetched from an external provider, identified by their **source** (project-independent) | `cache.dir/<ns>` (**cross-project** — one download serves every project in that region) | source identity | OSM region extract (`cache.dir/osm`, key = `extract_id`+upstream md5); population raster (`cache.dir/population`, key = provider/variant/year/bbox) |
| **2 — derived computations** | outputs of running code over inputs, identified by their **inputs** (project-dependent) | `artifact_dir/<ns>` (**per-project**) | `ctx.input_fingerprint` (= the runner idempotency material: params + upstream identity + source content) | OSM parse (`…/osm/standardized`), network graph (`…/network/graph`), GTFS stats (`…/gtfs/stats`) |

`LoaderContext` carries both durable roots (`cache_dir`, `artifact_dir`) plus the per-loader
`input_fingerprint` and the `force_refresh` flag — all threaded by the runner. When a durable root
is absent (legacy callers / tests), the tier falls back to per-run scratch (recompute each run,
never fail).

### Cache invalidation — three bust levels

1. **Per-apply `force_refresh`** (the user-facing one): `POST /projects/{id}/data-preparation/run?refresh=true` —
   surfaced as "Refresh sources" — one name, on the Data page and in the Analysis run menu. It is
   *operational*, never written to the config snapshot or the apply identity. It opens a **fresh
   ingestion_run** (the runner salts the idempotency key with the run id) and `get_or_build(force=…)`
   rebuilds every artifact, so a rebuild pulls the latest upstream (e.g. the current Overpass /
   Geofabrik snapshot). Population's `force_refetch` is driven by the same flag.
2. **Operational**: deleting `cache.dir/<ns>` (Tier 1) or `artifacts/<project>/<ns>` (Tier 2) is
   always safe — the next apply rebuilds.
3. **Global kill-switch**: `cache.enabled=false`.

## Production properties (what keeps a cache from biting)

- **Fail-open** — every `get`/`set` is wrapped; a backend fault (disk full, corrupt file,
  permissions) logs and degrades to the source. The cache is never a hard dependency.
- **Single-flight** — geocoding misses resolve under the geocoder's request lock with a
  double-checked cache read, so N concurrent identical misses make **one** upstream call (a
  stampede would breach the 1 req/s cap and get us banned).
- **Stale-after-deploy** — keys carry a schema version (`geocoding:v1:…`, `region_preview:v1:…`);
  bump it when geocode-parse or geometry logic changes so old entries are ignored, not served.
- **Errors aren't cached** — only successful results; transient failures propagate so a retry can
  succeed.
- **Disk hygiene** — `threshold` (LRU prune) + TTL bound the directory; it's **disposable** (safe
  to `rm -rf`); keep it on a persistent volume (not `/tmp`).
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

- **Inspect:** `ls <data_dir>/cache/geocoding/`.
- **Bust everything:** delete `<data_dir>/cache/` (disposable) or set `GHSCI_CACHE__ENABLED=false`.
- **Bust one logic change:** bump the namespace's `:vN:` key prefix in code.
