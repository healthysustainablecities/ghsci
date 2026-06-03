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
