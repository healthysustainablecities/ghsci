# 12. Results paint from baked tiles; the feature-state join is capped

- **Status:** Accepted — 2026-10-02. Decision 2 superseded by
  [ADR 0015](0015-grid-block-pyramid-and-indicator-tiles.md) (2026-10-13):
  an unbaked metric paints from dynamic tiles, and the join is removed.
  Superseded for the grid by [ADR 0027](0027-rasters-are-served-as-value-tiles.md) (2026-12-14): grid values are raster value tiles.
- **Date:** 2026-10-02
- **Deciders:** Rossano (owner)
- **Related:** `26_FRONTEND_PERFORMANCE.md` (browser budgets),
  `src/ghsci/spatial/layer_registry.py` (`GEOJSON_MAX_FEATURES`),
  `svelte/src/lib/analysis/resultsController.svelte.ts`, maplibre-gl-js#6633

## Context

The results map paints one indicator per grid cell. The cell geometry comes from
vector tiles, and a value reaches a cell in one of two ways:

- **Baked:** the PMTiles archive carries the indicator as a tile attribute, and
  the paint expression reads it with `["get", slug]`. Switching metric changes a
  paint property, and MapLibre re-evaluates it in the worker.
- **Joined:** the client downloads the whole grid's values and its id list, then
  calls `setFeatureState` once per cell. MapLibre re-evaluates feature-state on
  the main thread, for every feature of every cached tile, on each change.

The joined path was the fallback for any metric missing from the tiles, at any
grid size. On MapLibre 5 a London zoom sequence measured 4,726 ms with 16 frozen
frames joined, against 1,062 ms baked. An external review asked for that path to
be bounded. MapLibre 6 fixed part of the cost (#7550, #7590, #7554), so the
question was measured again before deciding.

**Measurement (maplibre-gl 6.11.2, 2026-10-02).** Headless Chromium on a real
GPU (Apple M4 Max), an 800×600 map fitted to a square grid of N cells with uuid
ids promoted as in the app, 5 interleaved runs per configuration, and a
`fadeDuration` of 0. A switch loads metric `a`, then switches to `b`. A zoom run
is 8 `jumpTo` steps with an `idle` wait after each.

| N | Transport | Switch blocking, joined | Zoom run, joined ÷ baked | Zoom blocking, joined |
|---|---|---|---|---|
| 15k | GeoJSON | one 54 ms frame (4 ms) | 1.24 | 0 |
| 15k | MVT | none | 1.58 | 0 |
| 50k | GeoJSON | 77 ms | 1.65 | 0 |
| 50k | MVT | 61 ms | 2.17 | 0 |
| 365k | GeoJSON | 1,027 ms | 1.58 | 1,691 ms |
| 365k | MVT | 859 ms | 2.45 | 1,351 ms |

- Baked never produced a long frame, at any N.
- A joined switch costs one main-thread frame of about 2.2–3 ms per 1,000 cells.
  Its blocking crosses 50 ms between 35k and 50k cells.
- From 5.24 to 6.11.2, joined blocking on cached-tile zoom steps fell 85–89% at
  365k cells, and the zoom run halved. Joined is still worse than baked at every
  N.
- String ids are hashed to 32 bits before feature-state is applied, so two cells
  whose hashes collide share one value. That is about N²/2³³ wrong cells within
  one tile: 0.03 expected at 15k, 15 at 365k. Verified at 100k and 365k. Baked
  paint does not use feature-state and is unaffected.

## Decision

1. Results paint from baked tile attributes whenever the archive carries the
   metric.
2. The feature-state join runs only on a grid small enough for the GeoJSON
   transport, `GEOJSON_MAX_FEATURES` = 15,000 cells. That is the server's
   existing threshold, so the cap adds no second number. A metric missing from a
   bigger grid's tiles fetches only its bounded summary: the legend and summary
   are exact, the map paints no-data, and the legend says the metric is not in
   the map tiles yet. The next run bakes it.
3. Every pyramid layer has tiles. With no archive (tiles disabled, or a failed
   build) the dynamic route serves them, and the manifest advertises the pyramid
   switch (`native_min_zoom`) whenever tiles exist. A small grid used to get no
   results map at all.

## Consequences

- No metric switch transfers a whole-city value column on a grid above 15k
  cells, and the decoded id cache is bounded at 8 × 15k ids.
- At the cap, a joined switch can still cost one frame just over 50 ms on fast
  hardware. The timing qualification job judges the joinable worst case. If it
  fails there, the cap comes down rather than the budget going up.
- The hash collision stays on the joined path: at most about 0.03 wrong cells at
  the cap. Numeric tile feature ids would remove it, if the cap ever rises.
- Upgrade paths, when an unbaked metric on a large grid must paint: an
  `?indicator=` variant of the dynamic tile route that bakes on the fly, or a
  higher bake cap.
