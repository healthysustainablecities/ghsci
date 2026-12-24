# 22. A raster an index reads is a loader of its own

- **Status:** Accepted — 2026-12-05 (design approved by the owner). Stages 1 and 2 built:
  the year's NDVI and the two hot-season composites. Stage 3 (2026-12-07) lists on the
  Data page the datasets the scenes come from, not the composites: a composite is a
  processed product and that page is the inventory of what was downloaded
  (`docs/superpowers/specs/2026-12-07-data-page-remote-reads-design.md`). Stage 4
  (2026-12-07) draws one band of each composite on the Analysis map from its values, and
  groups the layer panel by theme
  (`docs/superpowers/specs/2026-12-07-map-raster-layers-design.md`).
  Amended by [ADR 0025](0025-urban-heat-legacy-methods.md) (2026-12-12): decision 4.
  Stage 4 amended by [ADR 0027](0027-rasters-are-served-as-value-tiles.md) (2026-12-14): the composites reach the map as value tiles,
  read from the loaders' own files.
- **Deciders:** Rossano (owner)
- **Related:** [ADR 0019](0019-green-space-and-urban-heat-from-open-imagery.md) (green space
  and urban heat from open imagery), which this revises in one point;
  [ADR 0003](0003-server-owned-project-workflow.md), note of 2026-12-05 (the plan changed
  without a version bump);
  the design, `docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`, with what
  was checked and what each choice costs;
  [`METHOD_REVIEW_SATELLITE_LAYERS.md`](../architecture/METHOD_REVIEW_SATELLITE_LAYERS.md);
  [`layers.py`](../../src/ghsci/loaders/builtins/_imagery_layers.py).

## Context

`GreennessLoader` and `UrbanHeatLoader` each did two jobs: read a year or a season of
satellite scenes into a composite, and measure that composite over the project's
features. The composites were files hidden inside the loaders. A run showed "Extract
greenery" for what was nine minutes of reading imagery and three seconds of measuring;
nothing else could read the raster (the map, the Data page, a second index); and a change
of a threshold was keyed with a change of scenes.

## Decision

1. **Each raster an index reads is built by a loader of its own**, on `NetworkLoader`'s
   pattern: the file is the product, kept in the loader's per-project durable store with a
   `meta.json` of the facts of its build, and the loader emits one small feature that
   points to the file and repeats those facts. Three layer loaders: `ndvi_year`,
   `s2_hot_season`, `landsat_hot_season`. Each has a feature type of its own, names
   `region` as its only upstream, and is optional.
2. **The index loaders extract.** `GreennessLoader` names `ndvi_year` as a required
   upstream, `UrbanHeatLoader` the two hot-season layers. They read a layer through
   `ghsci.loaders.builtins._imagery_layers.Layer` and do zonal statistics and their own arithmetic. They
   search no scene and build no composite.
3. **The feature is written from `meta.json`**, so a run that finds the file writes the
   feature of the run that built it, storage sees an identical feature, and nothing
   downstream is re-keyed. The period a layer stands for is the exception: it comes from
   the run, since two windows that find the same scenes share one file.
4. **The hot season is a function, not a loader** (`ghsci.imagery.chelsa.hot_season`).
   Each hot-season layer finds it for itself; CHELSA's monthly means are kept in the
   shared download store, read once per region. `UrbanHeatLoader` reads the season from
   the two layers and stops if they differ.
   *Reversed by [ADR 0025](0025-urban-heat-legacy-methods.md): the season is the `heat_season` loader.*
5. **A loader skipped because a required upstream failed fails the run only if it is
   itself required.** An imagery outage then gives: the layer failed, the index skipped,
   the run partial, earlier values kept. The index never runs without its layer, so "no
   layer" cannot be read as "no scene" and retire its observations.
6. **Each setting is read where it is used.** The scenes' settings (method, year, season,
   cloud limit) are the layers'; the threshold and the scale are the indices'. A change of
   green method or of season updates the layer and checks the index.
7. **No recipe, key or value changes.** The composites keep the key material and the file
   names they had. Every observation pinned on synthetic scenes before the split
   (`tests/unit/test_imagery_value_pins.py`) is reproduced after it.

## Consequences

- A run lists the layers as steps of their own, under "Layers", each with its duration.
- Sharing a raster between two indices is naming the same upstream. Reading one layer for
  green space and urban heat is then a change of declaration, once the method question is
  decided (the method review).
- Each layer is built once more after the stage that adds it: a loader's durable folder is
  per role, so the new loaders do not find the composites the old ones built. Every
  project shows its data preparation as out of date until it is run again.
- The plan grows by three loaders: three rows in the run's steps, three ingestion runs,
  three feature types, three uncredited source rows. Credits do not change.
- Deploy with no run in flight (ADR 0003's note).
- Climate zones, the age structure and the deprivation index are not layers: none is a
  stored raster of the season, and making them so is new behaviour, not a move.

## Alternatives considered

They are in the design, with why each fell: a download hook per loader; a download step
for raw scenes; layers kept per month in a shared store; dataset, search and layer steps
beside the loaders; one loader per green method; a loader for the season.
