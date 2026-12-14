# 24. One pin per source part: a project reads the same data until its owner moves it

- **Status:** Accepted — 2026-12-07 (design approved by the owner; built on `feat/unified-source-pins`). Amended by
  [ADR 0025](0025-urban-heat-legacy-methods.md) (2026-12-12): decision 4.
- **Deciders:** Rossano (owner)
- **Related:** `docs/superpowers/specs/2026-12-07-unified-source-pins-design.md` (the design);
  [`CACHING.md`](../architecture/CACHING.md) (source pins, Clear downloads);
  [ADR 0022](0022-raster-layers-are-loaders.md), [ADR 0023](0023-green-index-from-earth-engine.md) (the satellite loaders);
  [`16_SECURITY_AND_DEPLOYMENT.md`](../architecture/16_SECURITY_AND_DEPLOYMENT.md) (timetable pins);
  the loader specs under [`specs/loaders/`](../architecture/specs/loaders/).

## Context

A project's results must come back the same on every rerun until the owner chooses to move it to newer data. Only
OpenStreetMap came close: a project pin held the extract's identity, but reruns read the shared latest selection
(`cache_sources`), which another project's update check could move. Timetables promised the same differently, with a
SHA-256 in the project's settings. Satellite scenes, population, the climate zone map, GRDI and age structure promised
nothing: a rerun could quietly read a newer upstream. Chivasso failed twice in one run for the same reason (a pinned
OpenStreetMap extract and a timetable copy both gone), with two different repairs in two places of the interface. The
review that followed found three pinning schemes.

## Decision

1. **Every loader that reads data from outside the app is pinned, by the same rule.** After a successful run the
   project holds, per source part, the snapshot it read (`cache_project_sources`, key `(project, loader role,
   source_part)`, with `resolved_json`). Parts: `""` for a loader with one source; one per timetable (`dataset_id or
   feed_id`, `upload:{i}` for uploads); urban heat `grdi`, `lcz`, `age_structure/<ISO3>`.
2. **A loader describes its sources and never writes pins.** `source_selector(params) -> {part: selector}` (pure, no
   network: the settings that choose the source) and `resolve_source_with_context(..., pinned) -> {part:
   ResolvedSource}`. With a pin it rebuilds the same identity or raises `SourcePinUnavailable`
   (`source_pin_unavailable`, with the dataset's name). The runner decides which pin to hand over
   (`pinned_sources_for`, shared with the orchestrator's prefetch), and writes pins after a step that succeeded or was
   reused. A failed step never moves a pin. A pin applies only while its selector equals the current one, so a new
   region, year or dataset needs no update check.
3. **Pins are written with the cache on or off.** They are provenance, not cache.
4. **Settings choose, pins observe.** Pins are not in the settings snapshot. A timetable's SHA-256 and `pinned_for`
   leave the settings; a CHELSA-derived season window and scene ids are the hot-season layers' pin (CHELSA itself by
   its start month in the selector); the climate zone map's identity is its Zenodo address and version;
   population's pin is on the derived clip bytes, the fetch revision in the selector.
   *Amended by [ADR 0025](0025-urban-heat-legacy-methods.md): the season window's pin is `heat_season`'s; CHELSA is
   removed.*
5. **One action moves everything.** "Check for source updates" (`check_for_updates`) resolves every source afresh and
   moves the pins that changed; the step says "Updated" (`source_pin_moved`). The per-timetable "newer copy" and
   "Use the {year} copy" buttons are removed. A card for a timetable fixed to a dated copy offers "Use the latest
   copy" (it drops the `dataset_id`), since an existing project has no other way off that copy.
6. **Clear downloads keeps pins.** It frees disk and drops the shared resolver memo (`cache_sources`), never a pin.
   Sources replaced in place upstream (`replaced_in_place`) then fail with `source_pin_unavailable` until the update
   check; the dialog names the projects that may need one (five, then how many more). The byte budget keeps every pinned payload
   (`cache_retained_artifacts`).
7. **GTFS link slots are per owner.** A link's cached copy lives in its owner's slot, so one owner's pin never serves
   or overwrites another's. Known limit: an owner who only settings-checked a link (no pin) can have another owner's
   run served that download from the shared slot.

### Approaches considered

- **A. The runner owns pins for every source (chosen).** One owner, one rule; reuses the pin table, `ResolvedSource`
  and `SourceUpdateMode`. Cost: every external loader was touched once.
- **B. Each loader pins itself through a shared helper.** No runner change, but consistent only by convention, which
  is how OpenStreetMap and timetables drifted apart. Rejected.
- **C. Pins in the project settings snapshot**, as timetables did. Visible and exported with settings, but it mixes
  what the owner chose with what the app observed, and makes every upstream update a new snapshot that marks the whole
  project stale. Rejected.

### Owner's rulings (2026-12-07)

- **"Pin everything, satellite scenes included."** A new scene, a newly ended hot season, a newer timetable or a GRDI
  copy added later reaches a project only through "Check for source updates".
- **Approach A.**
- **"Keep pins" on Clear downloads.** Built as: keep every pin, drop the resolver memo `cache_sources` (the memo is not
  a pin; keeping it made a new project's first resolve fail after a clear). Flagged to the owner.
- **"Approve the rebuild".** Migration `control_sqlite/0013_unified_source_pins.sql` rebuilds `cache_project_sources`
  (SQLite drops a foreign key only by rebuilding the table) and is destructive by the migration runner's rule: the
  deploy needs `--approve-destructive`. No expand/contract split.

## Consequences

- A rerun never reads newer data silently. A gone snapshot is one failure, with one remedy, for every source.
- The first run after deploy: OSM and timetable pins are back-filled from what they held (an OSM pin whose memo moved on
  keeps its own identity and bytes, so it reruns from the clip cut from them, or fails closed without downloading); every other source resolves afresh and is pinned, so satellite figures may move once. Timetable,
  population and urban heat steps recompute once (their code hash moved) with unchanged values.
- Existing Mobility Database feeds that saved a dated copy stay on it until "Use the latest copy". New ones save no
  copy id: the pin holds it.
- Known limits: the unpinned cross-owner timetable case above; a timetable or age-structure pin from before this
  release whose project has not run since has no copy kept by its content, so another project's update check that
  replaces the shared latest copy first makes it fail as unavailable (a run keeps the copy from then on); a GDAL/rasterio upgrade that changes population's
  clip bytes fails population as unavailable until the update check; a country WorldPop had no product for fails
  closed if WorldPop later publishes one in the same release; CHELSA's bytes are not pinned (a release does not change,
  and the start month is in the selector).
- No archive of pinned payloads off the host; `CACHING.md` describes what one would do.
