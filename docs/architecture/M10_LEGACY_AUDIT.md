# M10 — Legacy Audit: Indicator Wiring (Accessibility + Aggregation)

Per CLAUDE.md "Per-milestone legacy audit" rule. M10 ships the
indicator subsystem against the M7-M9 curated features:
SamplePointLoader, AccessibilityLoader, and the 25 indicators in
[`11_INDICATOR_CATALOG.md`](11_INDICATOR_CATALOG.md).

**Reference repo:** https://github.com/healthysustainablecities/global-indicators (legacy v0).

This is a **concept inventory**, not a file-by-file copy. The v2
architecture splits the legacy ~954 LOC across three files into
two new loaders (in `loaders/builtins/`) plus 25 declarative
`@indicator`-decorated functions (mostly 5-20 LOC each).

## Legacy v0 surface

| File | LOC | Role |
|---|---|---|
| `process/subprocesses/setup_sp.py` | 542 | Sample-point + score-formula library (binary, soft-threshold, cumulative-gaussian) |
| `process/subprocesses/_07_locate_origins_destinations.py` | 221 | Origin/destination point setup |
| `process/subprocesses/_11_neighbourhood_analysis.py` | 359 | Per-sample-point distance + density computation |
| `process/subprocesses/_12_aggregation.py` | 374 | Sample → cell → region aggregation, population-weighting |
| `process/configuration/templates/indicators.yml` | — | Indicator metadata for reporting |

## Sample-point generation

**Legacy** (`setup_sp.py:259-321`): `create_full_nodes` walks the
pedestrian network's edges and emits sample points at every
30-metre interval along each edge. Each point inherits a
`point_id` and is spatially joined to its containing grid cell.

**v2 mapping**: `SamplePointLoader` (slice 10.1):
- Upstream `["region", "network", "grid_cells"]`.
- Reads `network` sentinel feature → loads pickled OSMnx graph from
  `attributes_json["artifact_path"]`.
- Walks each edge geometry; emits a `sample_point` feature every
  `interval_m` (default 30) along.
- Emits `feature_relationship_kind="spatial_containment"` rows
  with `parent_feature_id=grid_cell, child_feature_id=sample_point`
  (point_in_polygon test).
- These rows (plus the GridLoader-emitted
  `parent_feature_id=region, child_feature_id=grid_cell` rows)
  are what indicator Families 4-5 read for `grouped_by`
  resolution — both lookups are `child_type_slug=...`-filtered
  reads grouped by `parent_feature_id` (depth=1, direct parent;
  not transitive closure). The closure table is still
  maintained on top of them but no v1 indicator currently
  consumes the transitive walk.

Default 30 m matches GHSCI v0 + Higgs et al. 2019. Operators on
high-resolution work (campus accessibility, kerb-level analysis)
override; <10 m starts hitting OSMnx's edge-resolution noise floor.

## Accessibility computation

**Legacy** (`_11_neighbourhood_analysis.py:48-145, _07_*`): for each
sample point, computes:

1. **Distance to nearest destination per category**
   (`distance_to_nearest_<category>_m`). Uses pandana's
   `nearest_pois(category, num_pois=1, max_distance=accessibility_distance)`
   where `accessibility_distance` is the cap (default 500 m + a
   buffer; legacy uses 1500 m total search radius for soft scoring).
   Categories come from `osm_destination_definitions.csv`
   (M8 PoiLoader covers this). One observation per (sample_point,
   category).

2. **Distance to nearest open space variants**
   (`distance_to_nearest_public_open_space_any_m`,
   `distance_to_nearest_public_open_space_large_m`). Two observation
   keys per sample_point. The "large" variant filters polygons to
   ≥1.5 ha (configurable; M8 OpenSpaceLoader exposes the polygons
   with `area_ha` already computed).

3. **Distance to nearest GTFS stop variants**
   (`distance_to_nearest_pt_stop_m`, plus headway-filtered
   `distance_to_nearest_pt_stop_with_headway_le_30min_m` /
   `_le_20min_m`). Three observation keys per sample_point. Filters
   apply against the M8 GtfsLoader's `pt_stop` features by
   `attributes_json.headway_min`.

4. **Population density within 1000 m network buffer**
   (`population_within_1000m_network_per_sqkm`). Uses pandana's
   `aggregate(distance=1000, type='sum', decay='flat')` over
   population per network node, divided by buffer area in km².

5. **Intersection density within 1000 m network buffer**
   (`intersection_density_within_1000m_network_per_sqkm`). Same
   pandana aggregate over a per-node intersection-flag column
   (degree ≥ 3 nodes).

**v2 mapping**: `AccessibilityLoader` (slice 10.2 + 10.3):
- Upstream `["region", "network", "grid_cells", "osm_pois",
  "osm_open_space", "gtfs", "population"]`.
- Reads network graph from the `network` sentinel.
- Builds `pandana.Network` from the OSMnx graph (or computes
  shortest paths in pure NetworkX for small graphs / tests).
- Per sample_point:
  - Joins to nearest destination of each category via pandana's
    `nearest_pois` over POI features whose `category_id` matches.
  - Joins to nearest open space (any / ≥1.5 ha filter on
    `area_ha` attribute).
  - Joins to nearest pt_stop (any / `headway_min ≤ 20|30` filter).
  - 1000 m network buffer → sum of population from grid cells
    intersecting the buffer (bypass pandana, use shapely + the
    grid-cell `population_total_<year>` observation).
  - 1000 m network buffer → count of intersection nodes
    (intersections precomputed inside the loader as a derivation
    on the network graph).
- Emits `ObservationWrite` rows keyed by `attribute_key` per the
  catalog's input contract.

This is the M10 heavyweight — easily 400-600 LOC. Splitting into
slices 10.2 (distances) and 10.3 (density + intersections) keeps
each shippable independently.

## Score formulas

**Legacy** (`setup_sp.py:428-555`): three score formulas:

- **Binary** (`access_score = 1 if dist ≤ threshold else 0`).
- **Soft threshold** (`score = 1 / (1 + exp(k*(d-T)/T))`, `k=5`,
  `T=500`). The default v1 formula per
  [`11_INDICATOR_CATALOG.md`](11_INDICATOR_CATALOG.md) Family 1.
- **Cumulative Gaussian** (research / experimental).

**v2 mapping**: 8 sample-point indicator decorators (Family 1) each
read one observation, run the soft-threshold formula, emit one
`indicator_result` per sample_point. The formula is 4 lines of
numpy. All 8 indicators share the same kernel pattern — operators
override `threshold_m` / `slope` per project via `AccessScoreParams`.

## Composite indicators (Family 3)

**Legacy** (`_11_neighbourhood_analysis.py:225-358`):
- `daily_living = mean(food, convenience, pt, public_open_space)`
  (equal weights).
- `walkability = z(pop_density) + z(intersection_density) +
  z(daily_living)`. Z-scores against the 25-city benchmark (mean
  + sd shipped as Layer A reference data per
  `04_CONFIGURATION_MANAGEMENT.md`).

**v2 mapping**: 3 sample-point composite indicators
(`computation_kind="composite"`). Decorator declares
`IndicatorResultInput` for each upstream slug. Worker resolves
the dependency graph at planning time. Z-score reference benchmark
is a synthetic `feature_type="benchmark"` row with observations
keyed `walkability_z_reference` carrying mean/sd per component.

## Grid-cell + city-grain aggregations (Families 4 + 5)

**Legacy** (`_12_aggregation.py:374 LOC`): pandas groupby
`grid_cell_id`/`region_id`, mean across sample_points within each.
For city-grain, population-weighted using grid-cell
`population_total_<year>`.

**v2 mapping**: 5 grid-cell + 5 city-grain indicator decorators
(plus 2 grid-cell direct pass-throughs in Family 2-gc, read by
Family 5.3/5.4). The `grouped_by="grid_cell"` (Family 4) and
`grouped_by="region"` (Family 5) kwargs on the indicator's input
let the worker resolve the **direct parent relationship** lookup
(depth=1, not a transitive closure walk because both
sample_point→grid_cell and grid_cell→region are direct parents)
and hand the kernel `dict[group_id, list[ResultRow]]`. The 374 LOC
of legacy aggregation boilerplate disappears — the framework
owns it.

## Reference benchmark (z-score for walkability_index)

**Legacy**: 25-city mean/sd shipped as a hardcoded dict in
`setup_sp.py`, used to z-score walkability components. Sourced
from Liu et al. *Lancet Global Health* 25-city study.

**v2 mapping**: bundled `data_source` row with
`integration_role="reference_benchmark"`, plus a synthetic
`feature_type="benchmark"` carrying observations
`walkability_z_reference` (mean + sd per component). Loaded at
app catalog init (Layer A per `04_CONFIGURATION_MANAGEMENT.md`).

## What v2 ports

| Legacy concept | v2 surface |
|---|---|
| `setup_sp.create_full_nodes` (sample point creation) | `SamplePointLoader.derive` (slice 10.1) |
| `setup_sp.cal_dist_node_to_nearest_pois` | `AccessibilityLoader.derive` distance step (slice 10.2) |
| `_11_neighbourhood_analysis` (density via pandana) | `AccessibilityLoader.derive` density step (slice 10.3) |
| `setup_sp.binary_access_score` / `soft_access_score` | `@indicator` Family 1 kernels (slice 10.4) |
| daily_living + walkability composites | `@indicator` Family 3 kernels (slice 10.4) |
| `_12_aggregation` (groupby pandas) | `@indicator` Families 4 + 5 (slice 10.4); framework owns the groupby |
| Hardcoded 25-city z-score benchmark | Layer A bundled `reference_benchmark` (slice 10.5) |

## What v2 explicitly DELETES from v0

- The 374 LOC of `_12_aggregation.py` collapses into 10
  decorator-driven kernels. The framework's planner + worker
  (M5 + M6 + M10.4a) handles the direct parent-relationship lookup + groupby + result_set
  lifecycle.
- The hardcoded 25-city benchmark dict moves to a queryable
  reference observation (operators can override per-project for
  research that doesn't want the global benchmark).
- Pandana's `nearest_pois` cap-via-category-budget is replaced by
  the indicator-side `threshold_m` parameter — score=0 beyond
  threshold; no separate cap step.
- The "filter sample points by valid_id" data-cleaning logic is
  obviated by the canonical `is_current=True` retire-then-insert
  semantics already enforced at the storage layer.
