# Unified source pins: one way to know what a project was prepared from

Date: 2026-12-07. Status: design, approved approach A (owner, 2026-12-07).

## Intent

A project's results must come back the same on every rerun until the owner
chooses to move it to newer data. Today only OpenStreetMap comes close: its
reruns read the shared latest selection in `cache_sources` (keyed by selector,
so another project's update check can move it), and its project pin supplies
only the raw SHA-256 and the freshness probe; timetables promise it a different way (a SHA-256 in the project's
settings); satellite scenes, population, CHELSA, the climate zone map, GRDI and
age structure promise nothing, so a rerun can quietly read a newer upstream. The
owner wants one mechanism for every data source, **satellite scenes included**
(owner's ruling, 2026-12-07), and one place to update.

Why now: Chivasso failed twice in one run for the same reason (a pinned OSM
extract and a timetable copy both gone), with two different repairs in two
places of the UI; and the review that followed found three pinning schemes.

## Goals

1. Every loader that reads data from outside the app records, after a successful
   run, exactly which upstream snapshot it read: one row per (project, loader
   role) in `cache_project_sources`, written by the loader runner.
2. An ordinary rerun (`source_update_mode="use_available"`) reads the pinned
   snapshot, never a newer one. If the pinned snapshot cannot be read any more,
   the step fails with one error code, `source_pin_unavailable`, naming the
   dataset and pointing to "Check for source updates".
3. "Check for source updates" (`check_for_updates`) resolves every source afresh,
   moves the pins whose snapshot changed, and reports which ones moved.
4. The cache's size budget keeps every pinned payload, for every source. #972
   (unmerged, branch `fix/keep-pinned-sources`) does this for OSM through
   `cache_retained_artifacts`; this work depends on it landing.

## Non-goals

- No archive of pinned payloads off the host (`CACHING.md` describes what one
  would do; not built here).
- No per-source "update only this one" action. One update action for the
  project. (Timetables lose their per-feed "Use the newer copy" button; see
  below.)
- No change to which data a project uses (dataset choice, year, feed, region):
  those stay in Settings. A pin records which *snapshot* of that choice was read.
- No change to what any loader computes. No value moves on the first rerun after
  the change, other than through sources that had already moved upstream and
  were not pinned before (see Migration).

## Anti-goals

- A rerun that silently reads newer data. That is the defect this removes.
- Pins in the project's settings snapshot. Settings say what the owner chose;
  pins say what the app observed. Mixing them makes every upstream update a new
  settings snapshot and marks the whole project stale.
- Each loader reading and writing the pin table itself. That is how OSM and
  timetables drifted apart. The runner owns pins; loaders only describe sources.

## Approaches considered

- **A. The runner owns pins for every source (chosen).** Every external loader
  implements the `resolve_source_with_context` hook (OSM and the satellite
  loaders have it; GTFS and the population raster grid use `source_fingerprint`
  and fetch in `prefetch_source` / `resolve_runtime_params`, so they gain it and
  their fetch moves behind identity composition); the runner pins
  what each step resolved, hands the pin back on ordinary reruns, and moves it on
  an update check. One owner, one rule; reuses the pin table, `ResolvedSource`
  and `SourceUpdateMode` that exist. Cost: every external loader is touched once.
- **B. Each loader pins itself through a shared helper.** No runner change, but
  consistency by convention; rejected for that reason.
- **C. Pins in the project settings snapshot**, as timetables do now. Visible and
  exported with settings, but mixes choice with observation and over-invalidates;
  rejected.

## Design

### The contract a loader fulfils

Two class methods on every loader that reads external data:

- `source_selector(params) -> str` **(new, pure, no network)**: a digest of the
  parameters that choose the source (OSM: AOI bbox + extract source; NDVI year:
  collection, year, acquisition bounds, cloud cap, method; population: dataset
  id + AOI; a timetable: feed id + provider; CHELSA: variable set + period;
  GRDI: year; etc.). A pin applies only while its `source_key` equals the current
  selector, so changing the region, the year or the dataset re-resolves on its
  own, without "Check for source updates".
- `resolve_source_with_context(params, *, cache_catalog_path, cache_enabled,
  source_update_mode, pinned: ResolvedSource | None) -> ResolvedSource`
  **(existing hook; gains `pinned`)**. With `pinned` given, the loader returns a
  `ResolvedSource` with the **same `identity_sha256`** rebuilt from it (for
  example fetching the pinned STAC items by id), or raises
  `SourcePinUnavailable`. With `pinned=None`, it resolves afresh as today.

Both hooks work on **parts**: `source_selector` returns `dict[str, str]`
(part → selector) and the resolve hook takes `pinned: Mapping[str,
ResolvedSource]` and returns `dict[str, ResolvedSource]`. A loader with one
source uses the part `""`; timetables use one part per feed id; urban heat one
per input file. The step's identity is a digest over its parts' identities in
part order. A part whose selector is gone (a feed removed) loses its pin; a new
part resolves afresh.

`ResolvedSource` keeps its shape. `identity_sha256` names the snapshot
(OSM: extract id + validator; STAC: the sorted scene ids; Earth Engine: the
scene PRODUCT_IDs; a file download: its SHA-256; a timetable: the feed file's
SHA-256). `content_sha256` names the bytes when the loader knows them.
`metadata` must hold only what is needed to rebuild the source from the pin and
must be JSON; bulky payloads (full STAC items) are not stored: the loader
re-reads them from the pinned ids.

### What the runner does (`ghsci.loaders.runner`)

At identity composition (`_compose_identity`), for a loader with the hook:

1. `selector = cls.source_selector(params)`.
2. `pin = catalog.get_project_source(project, role)`.
3. If `source_update_mode == "use_available"` and `pin` and
   `pin.source_key == selector`: call the hook with `pinned=pin.resolved`.
   Otherwise call it with `pinned=None`.
4. The returned identity feeds the idempotency key exactly as today, so an
   unchanged pin reuses the earlier ingestion (`reused_ingestion`).

After a successful (or reused) pass, `_pin_source` upserts the pin for **every**
provider (the `provider == "osm_extract"` filter goes), storing the
`ResolvedSource` as JSON. A failed step never moves a pin. Pins are written
whenever the control plane exists, whether or not the cache is enabled: they are
provenance, not cache (builder's call, recorded; today `_pin_source` requires the
cache).

OSM stops reading the shared `cache_sources` selection on an ordinary rerun: the
pin is the only thing that says which extract a project reads. `cache_sources`
stays the cross-project record of the latest resolution, which the freshness
probe and the update check use.

The selector/pin rule is one shared function,
`pinned_sources_for(catalog, project_id, loader_role, selectors, mode) -> dict[str, ResolvedSource]`,
called by both the runner and the orchestrator's prefetch (which runs before the
runner composes identity, `orchestration/orchestrator.py` `_downloads_source`).

`force_redownload` behaves as `check_for_updates` for resolution and also
bypasses the artifact cache, as today.

### Storage

`cache_project_sources` is rebuilt (SQLite needs a table rebuild to drop a
foreign key) as:

- key `(project_id, loader_role, source_part)`: `source_part` is `''` for a
  loader with one source, and the feed id for each timetable, so one vanished
  feed blocks only itself and an update moves only the feeds that changed;
- `resolved_json TEXT` (the pinned `ResolvedSource`, validated on read);
- no foreign key to `cache_sources`: STAC, Earth Engine, timetable and local
  sources never write that table, and a pin must not depend on it.

`content_sha256` stays (it feeds `cache_retained_artifacts`). One forward
migration in `control_sqlite`; `cache_retained_artifacts` is recreated with it.

### The source prefetch stage

The `.download` tasks (`prefetch_source` on OSM, GTFS, raster grid) run before
loaders and fetch what the loader will read. They take the same pinned
`ResolvedSource` from the runner's decision (same selector and mode rule), so the
prefetch never downloads a newer snapshot than the loader will accept.

### Errors

One exception, `SourcePinUnavailable(ValueError)` with
`error_code = "source_pin_unavailable"` and a `dataset` attribute (the panel's
name for the source). It replaces `NewerOsmExtractAvailable` and
`GtfsFeedChanged`; their messages fold into one catalogue entry in
`svelte/src/lib/api/diagnostics.ts`: "The {dataset} this project was prepared
from is no longer available. Choose Check for source updates in the run button's
menu to move to the current one; results will change." OSM keeps its clip
fallback: it raises only when neither the extract nor its clip is left.

### Clear downloads keeps pins (owner's ruling, 2026-12-07)

`maintenance_service.clear_downloads` empties `cache.dir` and drops the catalog
rows for those payloads, but no longer deletes `cache_project_sources` or
`cache_sources` (`forget_payloads_under` loses its two `DELETE`s). Clearing
downloads frees disk; it never changes which snapshot a project reads. Sources
that can be fetched again download the same snapshot; a source whose upstream
moved fails with `source_pin_unavailable` until the update check. The
confirmation in Settings → Maintenance names the projects that will need an
update: those with a pin whose loader marks its upstream as replaced in place
(`ResolvedSource.metadata["replaced_in_place"] = true`: OSM extracts, timetable
URLs). A new read-only endpoint lists them for the dialog.

### "Check for source updates"

The run button's existing menu item starts a data-preparation run with
`source_update_mode="check_for_updates"`. Every external loader resolves afresh;
the runner moves pins that changed. The run's Details panel marks a step whose
pin moved ("Updated"), using a counter the runner records (`source_pin_moved`),
next to the "Cached" rule of #973. The freshness probe in
`api/workflow_service._remote_osm_source_changed` becomes per loader: a loader may
implement `source_changed(pin) -> bool | None` (cheap upstream check; OSM keeps
its MD5/ETag check), and the project shows "Source updates available" when any
returns `True`. Loaders without it return `None` (unknown) and are checked only
by the explicit action.

### Timetables

The feed's SHA-256 leaves the project settings (`GtfsFetchSpec.sha256`): the
settings keep which feed (provider, feed id, dataset id or URL), the pin keeps
which copy. The per-timetable "Use the newer copy" button and its
`gtfs_feed_changed` state in `TimetableCard.svelte` go; a changed feed surfaces
through `source_pin_unavailable` and the project-wide update action. The "Use the {year} copy" offer built on `pinned_for`
(`_gtfs_fetch.py`) goes with it: a newer copy reaches the project through the
same action. Each feed is its own `source_part`.

### Satellite scenes

`ndvi_year`, `landsat_hot_season`, `s2_hot_season` pin the sorted scene ids.
Their `source_key` today is `"collection/year"`; it becomes the selector digest.
The full STAC items leave `ResolvedSource.metadata`: with a pin,
`resolve_source_with_context` fetches the items by id (STAC `ids=` search; Earth
Engine `ee.ImageCollection` filtered by PRODUCT_ID) and raises
`SourcePinUnavailable` if any is missing, and `derive` reads them from there.

The hot season's window depends on today's date (`hot_season.py`). It is part
of the snapshot, not the selector: a new season reaches a project only through
"Check for source updates" (follows the owner's ruling "pin everything";
recorded).

Urban heat's GRDI, CHELSA, climate zone map and age structure are pinned as
`source_part`s of the `urban_heat` role, each by file SHA-256. GRDI today is
"which local copy this deployment has"; when an operator adds GRDI later, an
existing project gets it only through the update check (same ruling; recorded).
CHELSA, the climate zone map and age structure are read in
`resolve_runtime_params` / `derive` today; they move behind the hook.

### Migration

On the first run after deploy:

- OSM pins already exist. `resolved_json` is back-filled from the `cache_sources`
  row only when that row's recomputed identity equals the pin's
  `identity_sha256`. A pin that cannot be back-filled (row missing, or moved on by
  another project's update check) fails closed: the next ordinary run raises
  `source_pin_unavailable` unless OSM's clip fallback finds the pinned bytes.
  Re-resolving it would be the silent move this design removes (builder's call,
  recorded).
- Timetable pins are seeded from each feed's settings `sha256` before the field
  is removed (migration reads the draft and snapshot configs).
- Every other source has no pin: its first run after deploy resolves afresh and
  pins what it reads. For satellite layers that may pick up scenes published
  since the last run, once. The CHANGELOG says so.

### Tests (what must be proven)

- Runner: a pinned source is handed to the hook and its identity reused; a
  changed selector re-resolves; `check_for_updates` moves the pin; a failed step
  never moves it. Fake loader, no network.
- Each loader: with `pinned`, returns the same identity; raises
  `SourcePinUnavailable` when the snapshot is gone.
- Prefetch and loader agree on the snapshot under a pin.
- Budget: a pinned timetable and a pinned population file are kept
  (`cache_retained_artifacts`), as OSM is.
- Migration: OSM back-fill and timetable seeding.
- Frontend: one diagnostics entry; the Updated marker.

## Constraints

- Lands after PR #969 (Earth Engine green route), which rewrites `ndvi_year`;
  build on its merged `main`.
- Embedded DuckDB and the SQLite control plane only (single-machine edition).
- `mypy --strict` clean; run tests with the project `.venv`.
- Commits stage explicit paths.

## Left to the builder

- Exact selector inputs per loader, so long as they are exactly the parameters
  that choose the source.
- Whether urban heat's four inputs are one identity or several roles.
- Order of loaders in the plan (suggested: runner + OSM first, timetables,
  satellite, then the rest).
