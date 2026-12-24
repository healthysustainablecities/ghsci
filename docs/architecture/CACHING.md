# Caching

GHSCI caches at three distinct levels. They have different identities and must
not be collapsed into one generic “cache”.

| Layer | Library | Scope | Persistence |
|---|---|---|---|
| **Client** | [`@tanstack/svelte-query`](https://tanstack.com/query) v6 (runes-native) | dedups + caches API reads **in-session** | in-memory |
| **Server** | [`cachelib`](https://pypi.org/project/cachelib/) (Pallets); map tiles in SQLite | memoizes expensive/external work | **`FileSystemCache`** = plain pickled files in a directory (survives reload/restart); map tiles in one SQLite file |
| **Loader artifacts** | filesystem payloads + SQLite catalog | source objects and derived artifacts | durable, cross-process |

The two layers answer different halves of "don't call the same thing twice": the client stops the
browser re-issuing an identical request within a session; the server stops the *backend* re-doing
the work (re-hitting Nominatim, re-computing geometry) across requests, clients, **and reloads**.

## Server layer — `cachelib`

`src/ghsci/caching.py` is the only custom code: `get_cache(namespace, deployment)` returns a
fail-open, namespaced `cachelib` instance per `CacheSettings`. No port, no adapters — `cachelib`
already provides the backends. The one exception is `map_tiles`, whose `file` backend is a SQLite
store of its own ([below](#map-tiles--the-sqlite-tile-store)), opened with `open_map_tile_cache`.

**Namespaces (v1):**

| Namespace | Backend | TTL | Why |
|---|---|---|---|
| `geocoding` | file | 7 d | Nominatim's policy **requires** caching; a reload/restart serves a resolved boundary (e.g. Turin) with **zero** upstream calls |
| `region_preview` | file | 30 d | memoizes the resolved `RegionSummary` (geometry + area) by `preview_hash` |
| `custom_area_preview` | file | 30 d | memoizes the `CustomAreasPreview` of a file of custom areas, by the digest of the region geometry it clipped to, the rules and shape versions, the file's sha256 and its read options |
| `gtfs_check` | file | 6 h | one GTFS feed's facts for one study area, keyed by the feed URL and the area's geometry; a feed's trips per date (`days|{url}`), for the days route; and an added feed's full check (`full|{sha256}|{area}|{loader params}`) |
| `map_tiles` | file (SQLite) | 7 d | baseline MVT tiles of the dynamic tile route, keyed by project, build generation, layer, tile and result set; at most 1024 tiles and 512 MiB |
| *(default)* | memory | 1 h | any other namespace, ephemeral |

**Config** (`GHSCI_CACHE__*`, see `04_CONFIGURATION_MANAGEMENT.md`): `enabled` (global kill-switch),
`dir` (derived from `storage.data_dir` → `<data_dir>/cache`, overridable), and a per-namespace
`{backend, ttl_s, threshold}` (plus `max_bytes` for `map_tiles`).

**No Redis in v1.** `file`/`memory` cover the single-machine, no-Docker posture. Redis is a future
one-line config swap (a `cachelib` backend) *if* we go multi-machine — not a dependency now.

### Map tiles — the SQLite tile store

`map_tiles` was a `FileSystemCache` until its size made cachelib's pruning the problem.
`FileSystemCache` prunes inside `set`: once it holds `threshold` entries, every write lists the
directory and opens every entry in it, twice. At the 1024-tile cap that is 20–30 ms per write on a
quiet machine and 45–120 ms at p50 on a busy one, and the tile route made the call on the event
loop, so once the cache was full every new tile held every request the process was serving. A burst
of 96 first reads against a full cache delayed the loop by 95–350 ms at p99.

`src/ghsci/storage/sqlite/tile_cache.py` replaces it with one database,
`cache.dir/map_tiles/tiles.sqlite` (it sits in the SQLite package because `import sqlite3` is
confined there, ADR 0003; it shares nothing else with the control plane):

- **Bytes in, bytes out.** One row per tile, keyed by the route's digest of project, generation,
  layer, z/x/y and result set; the value is the tile as served (an empty tile as `b""`, served as
  `204`). Nothing is pickled. Headers are the route's, unchanged.
- **Two bounds, least recently used first.** `threshold` caps the tiles and `max_bytes` their
  bytes; a write past either deletes the least recently used tiles in its own transaction, against
  counters kept by triggers. A read counts as a use: it is queued in memory and applied by the next
  write, so a read never writes. An expired tile reads as a miss and the recompute replaces it.
- **Never on the event loop.** The route makes every cache call on a worker thread
  (`anyio.to_thread.run_sync`) under a limiter of its own, `app.state.map_tile_cache_limiter`, so a
  hit never queues behind the threadpool's other work.
- **A read never waits.** WAL mode: a read sees the last committed state while a writer, in this
  process or another, evicts. Writes take `BEGIN IMMEDIATE` and wait at most 250 ms; a read takes
  no lock of the store's.
- **Several API processes, one directory.** Writers serialize through SQLite's lock, and each
  write's eviction is in its transaction, so the bounds and counters hold with two writers
  (`test_two_processes_share_one_store`). LRU is approximate across processes: one process's reads
  reach the order when it next writes.
- **No fsync on the write path.** `synchronous = NORMAL` (a power cut can lose the last writes,
  never corrupt the file); a thread of its own checkpoints the WAL every 64 writes.
  `secure_delete = FAST`, because Debian and Ubuntu build SQLite with it on and zeroing every
  evicted tile's pages nearly doubled a large write.
- **Fail-open.** A locked, corrupt or missing database is a miss, logged at most once a minute.
  When the file is deleted under it — Clear downloads empties `cache.dir` while the API runs — the
  store closes its connections at the next tile and the next write starts a new file, so the space
  is freed, and deleting a corrupt file repairs the cache, without a restart.

**Opened apart from `get_cache`.** The API opens it with `open_map_tile_cache`, beside the store,
and `get_cache("map_tiles")` refuses the `file` backend. The indicator code reaches
`ghsci.caching` through the region loader, so every module that module imports is part of every
indicator's code identity (`_input_fingerprint.py`): opened from there, an edit to the tile store
would recompute every result, and it moves none.

**The old directory.** The store's first open, at API startup, deletes the files cachelib left in
`cache.dir/map_tiles/` — names that are a 64-hex SHA-256, or end in `.__wz_cache` — and logs how
many. Nothing else in the directory is touched. There is nothing to migrate: the old entries are
regenerated on first read.

**Budgets.** A write at the cap: p95 under 1 ms; event-loop lag during a burst of first reads: p99
under 20 ms (`26_FRONTEND_PERFORMANCE.md`, with measurements). `bench/bench_tile_cache.py` measures
both against cachelib (exit status non-zero on a miss); it depends on the machine, so it runs by
hand. In CI,
`tests/unit/api/test_tile_cache_off_loop.py` holds the lag relative to cachelib measured in the same
test, and checks that no cache call runs on the loop thread.

### The layers manifest and the access views' reads

**One layers manifest per map generation.** Listing a project's layers opens its database and takes
seconds on a large city, so the list is stored in the global database (`project_layers_manifest`).
`materialized_manifest` (`ghsci.api.layers_service`) is the only code that reads or writes it, for both
`/layers` and `/workspace`: it serves the stored row while the row names the current generation, has the
current shape and lists the archives and composites on disk, and builds it again otherwise. One build
runs at a time per project; requests that arrive meanwhile wait for it and get its result. While a run
holds the project database, or a data preparation is not published yet, nothing is built: a row that only lacks a new composite is still served, and
without a usable row there is nothing to list yet. The row holds no run state; each endpoint adds its own.

**The reads behind an access view** (`GET /access/{key}/view`) stay in memory, so moving the walking
distance pays only for the scoring. An entry belongs to one project, one published data preparation and
one published set of results. The four most recently used are kept.

### Image blocks — a second store of the same kind

`cache.dir/imagery/blocks.sqlite` keeps the Sentinel-2 and Landsat blocks a run has downloaded, for every
project and run, so another study area, another project or a changed scene list reads them instead
of downloading them (`ghsci.imagery.read.block_store`, `read_band`). It is this same
`SqliteTileStore`, opened by the loaders that read imagery with a budget of 16 GiB and no expiry,
since a scene's file does not change. The budget is a constant, on top of `cache.loader_max_bytes`,
so loader payloads and blocks can together take about 36 GiB of `cache.dir`. The key is the file (without its signature), the stored
level when the read asks for one, and the block's position (`href|level|row|col`; with no level `href|row|col`, as
before); the value is the block's pixels, a whole block, so a grid that overlaps it finds it. Clear downloads deletes it. A `force_redownload` neither reads nor writes it,
which is how to replace a block. `force_refresh` alone does read it: the runner also sets that to
repair a lost composite, and rebuilding an output asks for no fresher bytes.

It keeps what costs the download. Green space reads 40 m pixels (`read_window`,
`sentinel2.index_pass_on_tiles`): each tile on its own pixels, the bands at their stored 40 m level
and the scene classification at its own 20 m, all through the store and nothing warped remotely.
So a rebuild asks only for each file's header, whatever the tile's UTM zone. Urban heat's reviewed
method, removed in slice 5, read the same way (2026-11-17): the same 40 m level of `nir` and `red` and the same classification blocks, so
whichever of the two loaders runs second downloads none of them, plus the 40 m level of `swir16`.
Its Landsat scenes are read on their own 30 m pixels through the store too (`landsat.scene_reader`):
the quality band whole, the other seven files where it shows a clear pixel. A second project on a
city, a rebuilt composite or a repair (`force_refresh`) downloads no image block; a repair also
leaves WorldPop's age files where they are, which only `force_redownload`
fetches again. Green's two Earth Engine methods (`legacy_ee`, `legacy_ee_scl`) do not use the store: Earth Engine returns
the finished raster, which goes into the durable artifact cache below under a key of the recipe version (`ee-1`), the
method, the region, the grid and the scene ids Earth Engine returns for the year. A new or reprocessed scene changes the
key; an identical re-apply reads nothing.

Urban heat's first runs through it, under the reviewed method since removed (2026-11-17, the hot season of 2025,
imagery only):

| Region | Sentinel-2 / Landsat scenes | Build | On the wire | Kept in the store |
| ------ | -----: | -----: | -----: | -----: |
| Las Palmas (fixture region) | 36 / 30 | 22 s | 69 MB | 136 MB |
| Greater London (its boundary, 1,595 km²) | 324 / 24 | 265 s | 1,794 MB | 3.4 GB |

After the green index's year, Las Palmas's season downloads 65 blocks of `swir16` and its Landsat
blocks, and nothing else. London at 20 m, for comparison: 570 s, 4,450 MB, 6.9 GB kept, with no
`nir` or `red` block shared with the green index.

First runs of green space at 40 m, beside today's 10 m code in the same hour (2026-11-16, the scenes
of 2025, a link of 7 MB/s, `tests/perf/composite_probe.py`):

| Region | Scenes | On the wire, 10 m | 40 m | Composite build, 10 m | 40 m | Kept in the store, 40 m |
| ------ | -----: | -----: | -----: | -----: | -----: | -----: |
| Las Palmas (fixture region) | 98 | 483 MB | 78 MB | 26 s | 13 s | 149 MB |
| Turin (municipality and 1,600 m) | 620 | 4,561 MB | 518 MB | 280 s | 99 s | 1.2 GB |
| Rome (municipality and 1,600 m) | 407 | not run | 1,852 MB | not run | 483 s | 5.8 GB |

The 10 m figures leave out the scene classification, which that code warped and never kept. The
store keeps pixels, not the compressed bytes, so it holds two to three times what was downloaded.
Rome at 10 m was not run: at Turin's ratio of 10 m to 40 m bytes (8.8) it is about 16 GB.

Since 2026-11-17 the reads no longer wait on each other. A pass reads the classifications of its
tiles together, then the bands of each tile together (`sentinel2._pass`), and as many passes may be
read and waiting to be added as are being read, so one slow pass no longer idles the rest
(`composite.build_composite`). Passes are still added in their order, so the composite is the same
file, bit for bit, and the same blocks are kept. Cold builds before and after, in one hour (the
scenes of 2025, one stream of the link measured at 2 to 8 MB/s, `tests/perf/composite_probe.py`):

| Composite | Scenes | Before | After |
| --------- | -----: | -----: | -----: |
| Green space, Las Palmas, 40 m | 98 | 13.9 to 17.8 s (3 runs) | 10.5 to 11.6 s (5) |
| Green space, Tallinn, 40 m (two UTM zones) | 486 | 120 s | 57 and 63 s |
| Green space, Turin, 40 m | 620 | 97 s | 42 to 53 s (4) |
| Green space, Rome, 40 m | 407 | 149 and 189 s | 87 and 93 s |
| Urban heat's indices, Tallinn, June, 10 m | 47 | 57 to 69 s (3) | 48 to 55 s (3) |

These are the runs taken with nothing else running on the machine; two taken while tests ran beside
them are left out (Las Palmas 21 s and Tallinn 70 s, both after). The times of one build vary from
run to run on one link: Rome took 483 s on 2026-11-16 (the table above) and 149 s a day later on the
same code, and the 10 m build of Las Palmas took 26 s that day and 23, 29 and 37 s on this one.
Against those three 10 m runs, each followed by a 40 m run, the 40 m build of Las Palmas took 47 %,
36 % and 31 % of the time; Turin's took 17 % to 22 % of its 10 m build (241 s). 32 passes at once
stays (`sentinel2.MAX_READS`): Turin took 69 s at 16 and 74 s at 64.

A cancelled run stops reading at the next pass to be added: the passes being read finish, the ones
not started are dropped. Before 2026-11-17 it read every pass of the composite first, because the
cancel was asked for in the pool's threads, which do not see the run's probe.

Later that day, where the time of a build went was measured (Las Palmas, 98 scenes): 284 files
opened at 0.83 s each and 382 blocks read at 0.56 s each. A build waits far more than it downloads.
Two waits were cut. A pass's reads run on threads kept for the whole build (`sentinel2._pass`), so
a thread keeps its connection from pass to pass: opening a file took 0.9 s on a new thread and
0.55 s on one that had a connection, and a 360 KB block 0.8 s against 0.26 s. And the missing
blocks side by side along a row of a file are one read, so one request (`read._window_pixels`).
Not several rows at once: GDAL then opens a connection for each row, Rome's build held 772 sockets
and took 189 to 201 s against 108 to 126 s. The composites are the same files. Before and after,
one after the other, nothing else running:

| Composite | Before | After |
| --------- | -----: | -----: |
| Green space, Las Palmas, 40 m | 10.6, 10.9, 11.4 s | 8.7, 8.7, 8.8 s |
| Green space, Turin, 40 m | 69.8, 74.0 s | 30.0, 37.3 s |
| Green space, Tallinn, 40 m | 63.5, 64.8 s | 37.1, 51.4 s |
| Green space, Rome, 40 m | 116.5, 123.4 s | 89.7, 103.6 s |
| Urban heat's indices, Tallinn, June, 10 m | 39.3 to 64.5 s (10 runs) | 42.9 to 79.5 s (10) |

Urban heat's build shows no change: over ten runs of each the medians are 51 and 55 s, and either
spread is wider than that gap; the three slowest of the twenty were on the new code. At 10 m it
waits for the link. Measured between those runs,
the link carried about 15 MB/s, over 8 connections as over 64; at that speed Rome's 1,852 MB take
two minutes whatever the code does. The link moves: an hour later the same code built Rome in 61 s
and Turin in 26 s (one run each, with no run of the earlier code beside them). Against its 10 m build of before the 40 m read, in three pairs, the 40 m build of Las
Palmas took 20 %, 29 % and 33 % of the time (51.5, 34.7 and 36.5 s, then 10.5, 9.9 and 11.9 s).
Three more things were measured on Las Palmas and left out, for no gain: the bands of every tile of
a pass at once, the band files opened while the classification is read, and 64 passes at once.

The same work found a fault in the morning's change, which was merged by then. A reading thread holds four files open (its
connection, the two ends of a pipe, its hold on the block store), and with threads of its own for
each pass a build held 220 to 245 files open on Las Palmas and 455 to 577 on Turin. A macOS shell
gives a process 256. There Turin's build did not finish: reads failed, were tried again, and the
build was stopped after ten minutes. The threads are now as many as the limit allows
(`sentinel2._readers`: six files a thread, 128 left to the rest of the process), and the process
first asks for more, which a macOS shell grants. Turin then builds in 46 s with 489 files open;
where no more is to be had, in 69 s with 106 open, on 21 threads. A run is its own process, so the
limit raised is that run's.

The most memory a build's process holds did not change with any of this (two runs each way): 2.5
to 2.6 GB for Las Palmas at 10 m, 5.2 to 6.5 GB for urban heat's Tallinn at 10 m for June alone (its whole
season held 10.1 GB), 1.2 to 1.4 GB for Turin at 40 m. The rule that sets how many passes are read at once spends up to 8 GiB
whatever the machine has: a 10 m build on a machine with less is not provided for.
Since 2026-11-18 the rule counts 58 bytes a pixel for a pass and 26 more for each layer (84 with
one layer, 110 with two), where it counted 71 and 80; measured per pass at 40 m, 73 to 75 with one
layer and 87 to 92 with two, plus 9 a layer while a pass waits. At 40 m a season of urban heat
held 0.65 GB (Las Palmas), 2.2 GB (Tallinn) and 6.1 GB (London's bounding box, 2,900 km²), so
a machine with 8 GB does not hold a metro.

At 10 m, before this: Chivasso 2025 (311 scenes, 2.4 GB of
blocks): 103 s to fill the store, then 16 s to rebuild, 19 s with the study area moved 300 m.
Florence 2025: 50 s, 7 s and 3 s. The composite comes out bit-identical to one built without the
store, except that a pixel where tiles overlap can come from the other tile when the area moves
(`index_pass` prefers the tile that sees most of the grid clear, which saves 21 % of the blocks on
Chivasso): at most 0.0001 NDVI, on 0.00 % of pixels.

## Durable artifact cache — loader downloads + derived computations

Separate from the `cachelib` KV layer (small memoizations), loaders cache **expensive files**
through one shared primitive, `src/ghsci/loaders/_artifact_cache.py`. A proved output
manifest can skip a loader entirely. On a miss, a cache check still gates the
expensive operation **inside** the loader. See [the runtime contract](LOADER_RUNTIME.md)
for output-file recovery and cache-disable policy. Cache keys are **input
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
| **1 — source downloads** | bytes fetched from an external provider, identified by their **source** (project-independent) | `cache.dir/<ns>` (**cross-project** — one download serves every project in that region) | source identity | OSM region extract (`cache.dir/osm`, key = `extract_id`+upstream md5); population (`cache.dir/population` — the WorldPop country file and the AOI clip are separate artifacts, so the ~90 MB country download is reused across region tweaks; GHSL tiles are staging intermediates of the clip artifact, discarded after the mosaic); GTFS feed zips (`cache.dir/gtfs/<provider>`, identity-addressed by provider + feed id + the server-resolved download URL, also recorded in the manifest); MODIS's twelve monthly day-temperature maxima over a region for heat's open season (`cache.dir/modis/modis_season`, key = collection + year + the region's exact shape + CRS + scale; never refreshed); OpenStreetMap water polygons for heat's open land share (`cache.dir/osm_water_polygons`, one 864 MB download, pinned by the day it was fetched) |
| **2 — derived computations** | outputs of running code over inputs, identified by their **inputs** (project-dependent) | `artifact_dir/<ns>` (**per-project**) | `ctx.input_fingerprint` (= the runner idempotency material: params + upstream identity + source content + the loader's code identity), **catalog identity additionally project-scoped** by `get_or_build_cached` — a content key alone would make two projects with identical inputs fight over one catalog row | OSM parse (`…/osm/standardized`), network graph (`…/network/graph`), GTFS stats (`…/gtfs/stats`) |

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
| `use_available` | Recompute from the source snapshots the project's pins name. No metadata request, no search and no payload download on a healthy hit. This is the normal Run again / single-phase behavior. |
| `check_for_updates` | Resolve every source afresh and move the pins whose snapshot changed ("Check for source updates", the run button's menu item). OSM checks the selected extract's small MD5/HTTP validator and downloads only when it changed; satellite loaders search again; timetables, population and urban heat's files download a candidate and let the content hash decide whether downstream work changed. This is the only way a pinned source moves. |
| `force_redownload` | As `check_for_updates` for resolution, and also ignores healthy payload hits and rebuilds every affected artifact. Reserved for recovery/diagnostics rather than the normal UI path. |

Recomputation is a separate `recompute_policy` (`if_changed` or `always`). Source
policy is operational and is not part of project configuration.

### Source pins: one rule for every source

A project is prepared from exact snapshots of its sources, and a rerun reads the
same ones until the owner moves them ([ADR 0024](adr/0024-source-pins.md)). The
record is `cache_project_sources`, one row per `(project, loader role,
source_part)`:

- `source_part` names one source of a loader: `""` when it has one (OSM, the
  year's NDVI, a hot-season layer, the population raster), one per timetable
  (`dataset_id or feed_id`, or `upload:{i}`), and for urban heat `grdi`, `lcz`
  and `age_structure/<ISO3>`;
- `source_key` is the loader's **selector**: a digest of the settings that choose
  the source (region, year, dataset, provider, ...), computed with no network. A
  pin applies only while its selector equals the current one, so changing the
  region, the year or the dataset resolves afresh with no update check;
- `resolved_json` is the pinned `ResolvedSource` (identity, `content_sha256`
  when the bytes are known, the metadata needed to rebuild the source, such as
  scene ids or a season window), and `content_sha256` feeds the retained view
  (`cache_retained_artifacts`): the size budget never removes a file it names.

**Pins are not cache.** The runner writes them after every step that succeeded
or was reused, whether the cache is on or off, for every loader with a source;
a failed step never moves one. Loaders only describe their sources (selector,
resolve with an optional pin) and never touch the table. The orchestrator's
prefetch and the runner share one rule (`pinned_sources_for`), so a download
never fetches a newer snapshot than the loader would accept.

| Mode | What a pin does |
|---|---|
| `use_available` | The loader is handed the pin and must rebuild the same identity from it (fetch the pinned scenes by id, the pinned feed copy, the pinned extract) or raise `SourcePinUnavailable`. |
| `check_for_updates`, `force_redownload` | Every source resolves afresh and the runner moves the pins that changed; the step records `source_pin_moved` and its Details row says "Updated". |

`SourcePinUnavailable` (`error_code = "source_pin_unavailable"`, with the
dataset's name) is the one failure when a pinned snapshot is gone; the run
screen sends the user to "Check for source updates", where the results change.
The project's freshness probe asks each loader's optional `source_changed(pin)`
(OSM keeps its MD5/ETag check); loaders without it report unknown and are moved
only by the explicit action.

The OSM selector is the AOI plus provider preference. The catalog records the
chosen extract id, URL and upstream validator, and the project's pin, not the
shared `cache_sources` memo, says which extract it reads, so another project's
update check never moves it. Daily Geofabrik publication timestamps therefore do
not cause a normal recomputation to contact the network or create another 500+
MB cache entry.

`cache_sources` is only the cross-project memo of the latest resolution (a
resolver cache). Clearing downloads through `DELETE /api/v1/system/cache`
removes Tier-1 files, their catalog rows and that memo, and **keeps every pin**:
clearing frees disk and never changes which snapshot a project reads. Sources
that can be downloaded again give the same bytes; one whose upstream was replaced
in place (OSM extracts, timetable links and latest copies, WorldPop;
`metadata.replaced_in_place`) fails as `source_pin_unavailable` until the update
check. The maintenance dialog lists those projects (`GET` on the system router's
pinned-projects route, deployment admin only). The memo has to go because a new
project's first resolve must not trust an old resolution whose bytes are gone.

**The published record holds files too** ([ADR 0030](../adr/0030-published-runs-record-their-inputs.md)).
An update moves the pins before the run that needs them succeeds, so for a while
the results on show can come from files no pin names. The retained view therefore
also reads the hashes in the record of the current data preparation, and of the one
the current indicators were computed from. Records of older runs hold nothing, and
"Clear downloads" still removes everything in Tier 1.

**A saved snapshot does not depend on any of this**
([ADR 0031](../adr/0031-saved-snapshots-of-a-city.md)): it holds its own copy of each
file, outside the cache and the project's artifacts, and only its owner deletes it.
Running it again reads those copies, linked into the hidden project's `kept/` folder, and
never the cache of downloads ([ADR 0033](../adr/0033-running-a-saved-snapshot-again.md)). Comparing two snapshots
recomputes on shared terms; it reads that cache only to put the older population year on
the newer release ([ADR 0034](../adr/0034-comparing-two-saved-snapshots.md)).

The global `cache.enabled=false` switch disables loader reuse as well as small
server caches; builds fall back to scratch, and pins are still written.

### Pinned snapshots outlive their upstream

The LRU byte budget never evicts bytes a pin names (`cache_retained_artifacts`):
Geofabrik replaces a region's file under one URL every day, WorldPop and
timetable links republish in place, so once gone they could not be downloaded
again. Pinned payloads (OSM extracts, timetable zips, a country's age-structure
files) become ordinary Tier-1 cache when no pin names
them (the project moved to a newer snapshot, or was deleted), and they still
count toward the budget, which can stay above `loader_max_bytes` while pins hold
more than it. A GTFS link's cached copy sits in a slot per owner
(`link_cache_scope`), so one owner's pin never serves or overwrites another's
copy. A slot holds the latest copy, and an update check replaces it for every
project reading it; so each timetable zip and each country's age-structure files
a run reads are also kept under a key of their own content
(`_artifact_cache.keep_copy`, hard links where the filesystem allows), and a
pinned read looks there first (`kept_copy`). Another project's update check
therefore never takes the bytes this project is pinned to. Satellite scenes are not held (the provider keeps them): the pin is their
ids. Population's pin is on the derived clip bytes; a GDAL/rasterio upgrade that
changes them is a known limit, recoverable with the update check.

If the pinned extract is lost any other way (a disk replaced, a folder deleted by
hand), a rerun cannot download it again: the URL serves a newer one. OSM reruns
from what it derived instead. Its loader resolves the pin's
raw SHA-256, finds the clipped PBF cut from those bytes in the project's Tier-2
tree, proves it by the recorded digests (catalog member digest, manifest, the
raw SHA-256 the manifest names) rather than by path or name, and reads that clip
and the GeoParquet parsed from it. The project reads exactly the bytes it read
before, with no download. With nothing of the extract left (an extract too
small to be clipped, a region that changed, or a clip past the project's own
retention), the run fails as `source_pin_unavailable`. A download for a pinned
identity accepts only the pinned bytes, so the newer file never lands under the
old key; an MD5 mismatch the sidecar does not explain is reported as damage in
transit, which a rerun can fix. An unpinned source resolves and downloads
exactly as before.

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
- **Disk hygiene** — small cachelib namespaces use TTL/LRU thresholds; the map tile store is
  bounded by entries and bytes (1024 tiles, 512 MiB by default). Loader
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

- **Map tiles:** `sqlite3 <cache.dir>/map_tiles/tiles.sqlite 'SELECT * FROM tile_cache_usage'`
  gives the tiles held and their bytes. To empty the cache, use Clear downloads or delete
  `tiles.sqlite*`; a running API notices at its next tile.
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
