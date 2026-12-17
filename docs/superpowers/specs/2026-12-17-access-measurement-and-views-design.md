# Access as measurement + views; destination counts out — design

Date: 2026-12-17. Status: draft, awaiting owner approval.

## Intent

Separate what we **measure** from how a reader chooses to **look** at it.

- A **measurement** is computed once in the compute run and stored: the walking
  distance to the nearest destination of a category.
- A **view** is a reading of a measurement: a threshold, a scoring curve, an
  aggregation unit (grid cell, city, district) and a statistic (share within T, median,
  mean). Views are computed when the reader asks, never stored as indicators.
- A **published method** is one frozen view with a stable slug: binary, 500 m,
  population-weighted share. It exists because cross-city comparison, the composites
  (daily living, walkability), the scorecard and the legacy-shaped downloads need a
  fixed figure.

The balance with legacy: legacy's fixed figures (and the `legacy_v4_16` shortcuts) live
on as published methods; everything else becomes a view on stored distance.

Also in scope: the 45 destination count indicators describe the OSM input, not people's
lives (legacy only used them for a report map and a LaTeX table,
`_08_destination_summary.py`). They go. POIs are data and stay in the map's layers.

## Prior art (researched 2026-12-17)

- **`accessibility` R package** (Pereira, Herszenhut): the travel matrix is stored apart
  from land use; every measure (`cost_to_closest`, `cumulative_cutoff`, `gravity`, ...)
  is a pure function of (matrix, land use, parameters), decay pluggable. The model for
  "store the measurement, pass the measure as a parameter".
- **r5r**: decays step / logistic / exponential / linear; the cutoff means threshold
  (step), median (logistic), half-life (exponential).
- **Conveyal Analysis**: aggregation area and origin weight chosen at view time; shows a
  weighted histogram and percentiles; warns the mean misleads on skewed distributions,
  and about MAUP. Its trap: travel time is clipped at the largest cutoff, so later
  cutoffs are impossible.
- **cityseer / Pandana**: route once up to a horizon; radius and decay are cheap
  parameters afterwards.
- **dbt MetricFlow / Cube**: ratios aggregate numerator and denominator separately at
  the asked grain; only additive measures roll up; medians need raw rows or a
  histogram.
- **Access Across America, GHSCI (Boeing et al. 2022)**: published comparison figures
  stay fixed-threshold because they are the most transparent and comparable.

## Goals

1. Distance is the stored access measurement at the grid grain, as a raster.
2. The reader changes threshold, scoring and statistic, and aggregates to grid, city or
   any custom-area file, without a recompute run.
3. Published-method figures stay stored, unchanged, and are what the scorecard,
   composites, comparison and legacy-shaped downloads read. A view at the published
   parameters returns exactly the published figure (one function, tested).
4. What the Indicators panel shows stays one declaration on the indicator
   (`publication=MetricLabel(...)`, `metrics.published_metrics`); no second mechanism.
5. Retire the 45 count indicators; POIs are the Points of interest map layer, coloured
   by category with a show/hide checklist, spatial distribution only.
6. Add access for restaurant, cafe, food court, fast food, pub, bar.

## Non-goals

- No counts or densities of POIs anywhere (no table, no layer counts).
- No dynamic views under `legacy_v4_16` or `v1`: their grid value is a mean of
  street-point scores, which needs street-point distances; those are not stored
  (London: 1.6 M points per category). Those methodologies give published figures only.
- No change to how the composites or the 25-city reference are defined.

## Anti-goals

- A view at non-published parameters is never presented as "the indicator": it is
  labelled exploratory and stays out of the scorecard and the comparison.
- No second copy of the coverage-weighting rule in the browser: population weights go
  through `indicators/_weights.py` only.
- No averaging of shares across units: always re-aggregate weighted sums.
- Food & drink access copy stays neutral ("Distance to nearest bar"): proximity can be
  an exposure, not a benefit.

## Approaches

- **A. Stored grid distance + on-demand views (chosen).** Persist
  `grid_distance_<k>_m` as a raster; views computed per request from the distance and
  population rasters with the existing weighting code. Published figures stay stored
  slugs. Fits ADR 0028 (grid values are rasters) and paint-time colouring (ADR 0027).
- B. Precompute every view (thresholds × scorings × units as stored slugs). Rejected:
  slug explosion, recompute runs, and still no arbitrary threshold.
- C. Store street-point distances and compute everything from them. Rejected for now:
  1.6 M rows per category per city, needed only for legacy-method views.

## Design

### Three layers

| Layer | What | Stored? | Read by |
|---|---|---|---|
| Measurement | `grid_distance_<k>_m`: walking distance from the cell's representative street point to the nearest destination, metres; null = beyond the search horizon (`accessibility_distance_m`, default 1500) | yes, raster (ADR 0028) | map, views |
| Published method | `pct_access_500m_<k>_score` (grid, hidden step), `pop_pct_access_500m_<k>_score` (city), `area_pop_pct_access_500m_<k>_score` (district), composites | yes, as today | panel city figure, scorecard, compare, downloads |
| View | threshold T ≤ horizon; scoring binary / sigmoid (slope); unit grid / city / custom-area file; statistic share-within-T / median / mean | no | Analysis page controls |

### Measurement

- `grid_accessibility.py` already routes from one representative point per cell and
  discards the distance after scoring (`_score_rows`). It emits that distance as a new
  direct slug `grid_distance_<k>_m` from the same shared nearest-destination search: no
  extra Dijkstra. Always the representative point, routed by the project's methodology
  (so distances differ between methodologies, as their routing does); under a
  methodology whose city % is a per-point mean, the card's basis note says the two
  supports differ.
- The horizon is the largest threshold a view can ask for. Cells beyond it are
  "> horizon", never zero.

### Views

- **Map:** the grid distance raster is painted as a gradient, or as two colour runs
  split at T (a `color-relief` stop at `code(T)`, ADR 0027 encoding). Changing T is a
  paint change, no request. Threshold paint only at or above the exact zoom: overview
  blocks average distances without nulls or population weights, so a threshold there
  would mislead; below it the gradient shows with "zoom in to apply the threshold".
- **City / district figures** (revised after review, 2026-12-17): computed on the
  server per request by the same functions the published indicators use —
  `score_array` for the threshold/scoring, `grouped_population_weighted_mean` with the
  resolver's membership, multiplier and null rules for the aggregation — so a view at
  the published parameters (read from the result set's `parameters_json`, never
  assumed 500 m) equals the stored figure by construction, under any override. No
  histogram and no scoring maths in the browser. Statistics: share within T, and the
  population-weighted median distance ("> horizon" when beyond). Endpoint:
  `GET /projects/{id}/access/{key}/view?unit=…&threshold_m=…&scoring=…&statistic=…`.
- **Exactness test:** at the published parameters the view equals the stored
  `pop_pct_access_500m_<k>_score` and each `area_pop_pct_access_500m_<k>_score`.
- Views are offered only when the published grid value is the representative-point
  score (the default methodology). Otherwise the controls are disabled with a one-line
  reason.

### Published method and legacy

- Published slugs keep names, methods and storage. The scorecard (`reports/card.py`) is
  unchanged.
- **Per-point values file** (owner decision 2026-12-17). The compute run already holds
  every sample point's distances, scores, neighbourhood densities, daily living and
  walkability in memory (`RunScopedEphemeralResults`) and discards them. At the end of
  the run it writes them once to `sample_point_results.parquet` in the generation
  snapshot (`spatial/snapshots.py`), beside the snapshot's existing `sample_point`
  geometry layer and long tables. No database rows (the `GHSCI_PERSIST_SAMPLE_GRAIN`
  row path stays a research switch only), no recompute.
  - **Format: Parquet, wide** (revised after review): `feature_id` + one column per
    sample-grain slug, file metadata mapping each column to its result set; zstd 3,
    100 k-row groups. Wide because it is per run (the snapshot's long-table rule
    protects cross-generation shape, which this file does not need) and downloads
    become a join + rename, no pivot. Geometry is not repeated: the snapshot's
    `sample_point` GeoParquet layer has it. Never forces a reused set's recompute: a
    reused column is copied from the previous file by result-set id; an unchanged
    identity keeps the file.
  - **Downloads**: legacy column names (`sp_nearest_node_<dest>`,
    `sp_access_<dest>_score`, `sp_local_nh_avg_*`, `sp_daily_living_score`,
    `sp_walkability_index`), GeoParquet through the one writer, GeoPackage on request.
  - **CRS**: sample points are stored in the network's metric CRS (CLAUDE.md gotcha);
    the writer transforms them to `OGC:CRS84` like every export.
  - Size, estimated (to measure in the gate): Las Palmas ~29 k points ≈ a few MB;
    London 1.6 M points ≈ a few hundred MB before compression.
  - Pruned with the run's other artifacts.
  - It also makes views possible under `legacy_v4_16` / `v1` (their grid value is a
    per-point mean), lifting the non-goal above once phase 3 reads it.
- **Legacy-shaped downloads**: `indicators_region`, `indicators_grid`,
  `indicators_sample_points` with legacy column names, from published slugs under
  `legacy_v4_16` and the per-point file. GeoParquet is the stored and default download
  format; GeoPackage (legacy's own format) is converted at download time with DuckDB
  spatial (`COPY ... (FORMAT GDAL, DRIVER 'GPKG')`), streamed, never stored.

### Indicators panel ("Access to X")

- Map grid: `grid_distance_<k>_m` (metres), the new publication member at grid grain.
- Whole city: `pop_pct_access_500m_<k>_score` (% of people within 500 m), as today.
- The grid 0/100 (`pct_access_500m_<k>_score`) is no longer shown; it stays as the
  published step the city figure and the legacy grid layer read.
- A method control on the card: Published (500 m, binary) or Explore (T, scoring,
  statistic, unit). Explore figures carry an "exploratory" tag.

### Removals

Rule: everything that exists only for a retired thing is deleted — code, copy, tests,
fixtures, docs. Shared machinery still used elsewhere stays.

Destination counts (all 45 slugs):
- `destinations.py`: `count_noun`, `COUNTED`, `count_slug`, `grid_count_slug`,
  `per_sqkm_slug`, `per_sqkm_per_10kpop_slug`, the counted-only validator branch and
  docstring. Every row is routed (`access` required).
- `city_profile.py`: `_DESTINATION_POINTS`, `_destination_points`,
  `_grid_destinations`, `_region_destinations`, `_destination_count`,
  `_destination_ratios`, their `POINT_COUNTS` / `RATIOS` entries.
- `custom_areas.py`: `_DestCount`, `_DEST_COUNTS`, `_dest_count_kernel`,
  `_build_dest_count`, its registration and imports.
- `Topic.DESTINATIONS`; frontend `families.ts` `destinations` icon; `citySummary.ts`
  `OVERVIEW_SKIPS` entry.
- Tests: `test_destination_summaries.py`, `test_destination_summaries_worker.py`, the
  area-count tests in `test_custom_area_kernels.py`, the dest-count half of
  `test_custom_areas_add_up.py`; count slugs in `published_metrics.json`,
  `rollup_catalog_baseline.json`, the `+9/+18/+9` terms in
  `test_catalog_execution_contract.py`.
- Docs: count rows in `11_INDICATOR_CATALOG.md`; ADR 0021 `grid_dest_count_*` row gets a
  "retired 2026-12" note. Dated plans stay untouched.

Redundant access slug:
- `area_pct_access_500m_<k>_score` (street-point share per district; the people-based
  `area_pop_pct_*` covers it; nothing reads it): its access entries in
  `custom_areas._POINT_MEANS`, tests, fixtures.

Keep: `PointCount` / `Ratio` factories, block rule, `_area_point_counts` (intersection
counts use them); layer theme `destinations` (groups the POI layer); the POI loader and
`who_destinations.yaml`.

Retarget tests that used a count slug as an example (`test_block_rule.py`,
`test_indicator_families.py`, `test_indicator_outputs.py`,
`test_intersection_candidates.py`, svelte `scale.test.ts`, `areaModel.test.ts`,
`CitySummary.svelte.test.ts`) to a live slug.

### Additions

- `destinations.py`: `Access(...)` on restaurant, cafe, food_court, fast_food, pub, bar
  (neutral copy). Each gets the full access family plus the grid distance.
- POI layer (`layerCatalog.ts`, `paint.ts`, `MapLayersPanel.svelte`): paint by
  `category_id`, categorical palette, a category checklist filtering by `category_id`,
  persisted like other layer prefs. The category list (id + label) is the distinct
  categories of the project's own POI features, carried on the `poi` entry of the layer
  manifest: operators can supply their own category file (`who_destinations_path`), so
  the bundled YAML is not the list.

## Constraints

- Compute: six more categories ≈ +60 % on the accessibility step; grid distance adds no
  search.
- Storage: one more grid raster per category.
- Existing projects are recomputed; no compat for retired slugs.
- No loader changes, so no loader spec edits.

## Phasing (one branch, one PR at the end; phases are checkpoints)

1. **Counts out, POIs as a layer.** Removals, access on the six food & drink rows (they
   lose their counts, and a row must measure something), POI colouring/checklist.
2. **Access catalog.** `grid_distance_<k>_m`, delete
   `area_pct_access_*`, "Access to X" shows grid distance + city %.
3. **Per-point file + legacy-shaped downloads** (before views, after review). `sample_point_results.parquet` written at the
   end of the run; region / grid / sample-point layers with legacy column names;
   GeoParquet default, GeoPackage converted on download.
4. **Views.** View function + exactness test first, endpoint, map threshold paint,
   Explore controls.

## Decisions (owner)

1. 2026-12-17: per-point accessibility is downloadable, written to a GeoParquet file at
   the end of each run (option C), not stored as database rows and not recomputed on
   download.
2. 2026-12-17: one card per idea — unpublish the four "simple average" twins and the
   separate OSM / GTFS stop cards (they keep computing for `pt_any` and the legacy
   downloads).
3. 2026-12-17: delete the `GHSCI_PERSIST_SAMPLE_GRAIN` row path; per-point values are
   kept only in the snapshot file.
4. 2026-12-17: one branch, one PR at the end.

## Left to the builder

- Category palette (project colour tokens); exact access copy within the neutral rule.
- Histogram bin width (50 m proposed) and upper bound (the horizon).
- Whether `access` becomes a required field or a validator enforces it.
