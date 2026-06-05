# Indicator Catalog (v1)

This document is the **canonical roster of v1 indicators**. Every entry names its slug, family, `result_grain`, declared inputs (with the loader/observation that produces them), upstream indicator dependencies, and aggregation method. It exists so the rest of the architecture can be checked from inside the docs: every input listed here must trace back to a loader output documented in [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) or to an upstream indicator listed below.

The contributor surface (decorator signature, kernel contract, anti-patterns) is in [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md). The runtime model is in [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md). The data model the inputs reference is in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).

The catalog is the v1 reference set carried over from the legacy GHSCI methodology (per Liu et al., the 25-city Lancet Global Health series). Every indicator below ships in v1 unless explicitly noted.

## Catalog at a glance

26 indicators across seven rosters (5 families + 2 grid-cell sub-rosters):

| # | Family | Count | `result_grain` | Reads from |
|---|---|---|---|---|
| 1 | Direct sample-point access scores | 8 | `sample_point` | observations precomputed by `AccessibilityLoader` / `GtfsLoader` |
| 2 | Local-neighbourhood densities | 2 | `sample_point` | observations precomputed by `AccessibilityLoader` |
| 2-gc | Grid-cell composite densities | 2 | `grid_cell` | per-grid-cell mean of the sample-point density counterpart (`computation_kind="composite"`, `grouped_by="grid_cell"`) |
| 2-gc-d | Grid-cell direct population density | 1 | `grid_cell` | `RasterGridLoader` per-pixel population observations, read directly (`computation_kind="direct"`, pass-through, no aggregation) — `population_per_sqkm`, the population vertical slice ([`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md)) |
| 3 | Composite sample-point scores | 3 | `sample_point` | other indicators' results (`computation_kind="composite"`) |
| 4 | Grid-cell aggregations | 5 | `grid_cell` | sample-point indicator results via `grouped_by="grid_cell"` (direct parent relationship) |
| 5 | City-grain aggregations | 5 | `region` | grid-cell indicator results via `grouped_by="region"` (direct parent — `grid_cell.parent_type_slug='region'`) |

All sample-point and grid-cell indicators are reusable across cities; city-grain indicators are population-weighted means.

`grouped_by` resolution for Family 4 + 5 is a **direct** parent-relationship lookup (one closure level), not a transitive closure walk: `sample_point.parent_type_slug='grid_cell'` and `grid_cell.parent_type_slug='region'`. The transitive closure-walk primitive in `10_INDICATOR_EXECUTION.md` §"`grouped_by` resolution" is implemented for spec completeness but no v1 indicator currently uses it.

## Family 1 — Direct sample-point access scores (8)

Soft-threshold scoring of pre-computed accessibility observations against a fixed distance threshold (default 500m network distance). Score formula: `score = 1 / (1 + exp(slope * (distance_m - threshold_m) / threshold_m))`, slope default = 5 (per `accessibility_distance` and `soft_threshold_slope` parameter defaults from `04_CONFIGURATION_MANAGEMENT.md` Layer A).

| # | Slug | `value_type` | Reads observation (produced by) | Notes |
|---|---|---|---|---|
| 1.1 | `sp_access_fresh_food_market_score` | `numeric` (0–1) | `distance_to_nearest_fresh_food_market_m` (`AccessibilityLoader`) | category = `fresh_food_market` |
| 1.2 | `sp_access_convenience_score` | `numeric` (0–1) | `distance_to_nearest_convenience_m` (`AccessibilityLoader`) | category = `convenience` |
| 1.3 | `sp_access_pt_osm_any_score` | `numeric` (0–1) | `distance_to_nearest_public_transport_osm_m` (`AccessibilityLoader`) | OSM-tagged stops, any mode |
| 1.4 | `sp_access_public_open_space_any_score` | `numeric` (0–1) | `distance_to_nearest_public_open_space_any_m` (`OsmLoader`+`AccessibilityLoader`) | any size |
| 1.5 | `sp_access_public_open_space_large_score` | `numeric` (0–1) | `distance_to_nearest_public_open_space_large_m` (`OsmLoader`+`AccessibilityLoader`) | ≥ 1.5 ha (configurable) |
| 1.6 | `sp_access_pt_gtfs_any_score` | `numeric` (0–1) | `distance_to_nearest_pt_stop_m` (`GtfsLoader`+`AccessibilityLoader`) | any GTFS-derived stop |
| 1.7 | `sp_access_pt_gtfs_freq_30_score` | `numeric` (0–1) | `distance_to_nearest_pt_stop_with_headway_le_30min_m` (`GtfsLoader`+`AccessibilityLoader`) | filter via `pt_stop_median_headway_min_<period>` ≤ 30 |
| 1.8 | `sp_access_pt_gtfs_freq_20_score` | `numeric` (0–1) | `distance_to_nearest_pt_stop_with_headway_le_20min_m` (`GtfsLoader`+`AccessibilityLoader`) | filter ≤ 20 |

**Decorator skeleton (representative — applies to all 8):**

```text
@indicator(
    slug="sp_access_fresh_food_market_score",
    name="Sample-point access to fresh food market (soft-threshold score)",
    computation_kind="direct",
    result_grain="sample_point",
    value_type="numeric", unit="score_0_1",
    valid_min=0.0, valid_max=1.0,
    aggregation_method="mean",
    inputs={
      "distance_m": ObservationInput(
          attribute_key="distance_to_nearest_fresh_food_market_m",
          feature_type_slug="sample_point",
          cardinality="one",
      ),
    },
    parameters=AccessScoreParams,   # threshold_m, slope (defaults from catalog)
)
```

`AccessScoreParams` Pydantic model carries `threshold_m: int = 500` and `slope: float = 5.0`; defaults are app-catalog values, project may override.

## Family 2 — Local-neighbourhood densities (2)

Pass-through of pre-computed sample-point neighbourhood-density observations (default radius = 1000m network).

| # | Slug | `value_type` | Reads observation (produced by) |
|---|---|---|---|
| 2.1 | `sp_local_nh_avg_pop_density` | `numeric` (people/km²) | `population_within_1000m_network_per_sqkm` (`AccessibilityLoader` zonal aggregation against `population_per_sqkm` raster observations) |
| 2.2 | `sp_local_nh_avg_intersection_density` | `numeric` (intersections/km²) | `intersection_density_within_1000m_network_per_sqkm` (`AccessibilityLoader` — see "Intersection feature derivation" in [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md)) |

Both have `computation_kind="direct"`, `aggregation_method="mean"`. Radius is a parameter (`neighbourhood_distance_m`, default 1000) supplied by `AccessibilityLoader` parameters; the indicator simply names the corresponding observation.

## Family 2-gc — Grid-cell densities (2)

`computation_kind="composite"`, `result_grain="grid_cell"`. Per-
grid-cell mean of the sample-point counterpart, via
`IndicatorResultInput(grouped_by="grid_cell")`. Same kernel
pattern as Family 4 `local_walkability` (Pattern E,
`grouped_mean`).

| # | Slug | `value_type` | Aggregates (sample-point indicator) |
|---|---|---|---|
| 2-gc.1 | `local_nh_population_density` | `numeric` (people/km²) | `sp_local_nh_avg_pop_density` |
| 2-gc.2 | `local_nh_intersection_density` | `numeric` (intersections/km²) | `sp_local_nh_avg_intersection_density` |

These exist so Family 5.3 + 5.4 (`pop_nh_pop_density`,
`pop_nh_intersection_density`) can chain via
`IndicatorResultInput` and inherit fingerprint reuse.

Note on the v1.0 catalog: an earlier draft framed Family 2-gc as
"pass-through of grid-cell observations". v1.1 realigned **these two**
(`local_nh_*`) to the sample-point-aggregation (`computation_kind="composite"`)
shape — matches v0's actual behavior and closes the schedulability gap the
resolver feasibility filter exposed. The genuinely direct grid-cell density,
`population_per_sqkm`, ships as its own sub-roster (Family 2-gc-d below): it
*is* a pass-through over `RasterGridLoader` population observations.

## Family 2-gc-d — Grid-cell direct population density (1)

`computation_kind="direct"`, `result_grain="grid_cell"`. Read straight off the
grid cell's own population observation — no aggregation. The population vertical
slice's headline indicator and the first end-to-end indicator (resolved by the
minimal `[RegionLoader, RasterGridLoader]` chain; see
[`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md)). The only
modern grid-cell indicator with `computation_kind="direct"`.

| # | Slug | `value_type` | Reads from |
|---|---|---|---|
| 2-gc-d.1 | `population_per_sqkm` | `numeric` (people/km²) | `RasterGridLoader` per-pixel population observations on the grid cell (direct, pass-through) |

## Family 3 — Composite sample-point scores (3)

`computation_kind="composite"`. Read upstream `IndicatorResult`s and combine.

| # | Slug | Inputs (other indicator slugs) | Formula |
|---|---|---|---|
| 3.1 | `sp_access_pt_any_score` | `sp_access_pt_osm_any_score`, `sp_access_pt_gtfs_any_score` | element-wise `max` (whichever PT source scores higher per sample point) |
| 3.2 | `sp_daily_living_score` | `sp_access_fresh_food_market_score`, `sp_access_convenience_score`, `sp_access_pt_any_score`, `sp_access_public_open_space_any_score` | weighted mean (defaults: equal weights = 0.25; configurable per project via `overrides`) |
| 3.3 | `sp_walkability_index` | `sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`, `sp_daily_living_score` | sum of z-scores (each input z-scored against the bundled 25-city reference benchmark; mean/sd shipped as Layer A reference data — see [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), "App catalog") |

**Decorator skeleton (3.3 — most complex):**

```text
@indicator(
    slug="sp_walkability_index",
    name="Sample-point walkability index (z-score sum)",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    aggregation_method="mean",
    inputs={
      "pop_density":         IndicatorResultInput(
          dependency_indicator_slug="sp_local_nh_avg_pop_density"),
      "intersection_density": IndicatorResultInput(
          dependency_indicator_slug="sp_local_nh_avg_intersection_density"),
      "daily_living":        IndicatorResultInput(
          dependency_indicator_slug="sp_daily_living_score"),
      "benchmark":           ObservationInput(
          attribute_key="walkability_z_reference",
          feature_type_slug="benchmark",       # synthetic feature_type
          cardinality="one"),
    },
    parameters=ZScoreSumParams,   # carries the bundled benchmark dataset id
)
```

The `benchmark` feature_type is a synthetic single-feature row created at app init from the bundled `data_source` row with `integration_role='reference_benchmark'`. Z-score reference values (mean, sd per component) are observations on that benchmark feature.

## Family 4 — Grid-cell aggregations (5)

`grouped_by="grid_cell"` on a sample-point indicator-result input. The worker resolves containment relationships (sample_point → grid_cell, `relationship_kind="spatial_containment"`) and hands the kernel `dict[grid_cell_id, list[ResultRow]]`.

| # | Slug | Aggregates (sample-point indicator) | Aggregation |
|---|---|---|---|
| 4.1 | `pct_access_500m_fresh_food_market_score` | `sp_access_fresh_food_market_score` | mean ⇒ % accessible (the score is already 0–1) |
| 4.2 | `pct_access_500m_convenience_score` | `sp_access_convenience_score` | mean |
| 4.3 | `pct_access_500m_pt_any_score` | `sp_access_pt_any_score` | mean |
| 4.4 | `pct_access_500m_public_open_space_any_score` | `sp_access_public_open_space_any_score` | mean |
| 4.5 | `local_walkability` | `sp_walkability_index` | mean |

Family 4 ships exactly 5 grouped-mean indicators. The two grid-cell direct densities (`local_nh_population_density`, `local_nh_intersection_density`) are now their own roster (Family 2-gc above); they are NOT counted in Family 4 because Family 4 is `grouped_by` aggregations of sample-point indicator results.

## Family 5 — City-grain aggregations (5)

`grouped_by="region"` on a grid-cell indicator-result input. Because `grid_cell.parent_type_slug='region'`, this is a **direct** parent relationship lookup (depth=1) — the worker reads current relationships from `curated.feature_relationship` for kind=`spatial_containment`, child_type_slug=`grid_cell`, and groups by `parent_feature_id`. No closure walk is required.

All five are **population-weighted means** — the kernel weights each grid cell's value by its `population_total_<year>` observation. The population observation is read as a sibling `ObservationInput` keyed by the same grid_cell id.

| # | Slug | Aggregates | Weight |
|---|---|---|---|
| 5.1 | `pop_pct_access_500m_fresh_food_market_score` | `pct_access_500m_fresh_food_market_score` (grid_cell) | `population_total_<year>` per grid_cell |
| 5.2 | `pop_pct_access_500m_pt_any_score` | `pct_access_500m_pt_any_score` (grid_cell) | same |
| 5.3 | `pop_nh_pop_density` | `local_nh_population_density` (grid_cell) | same |
| 5.4 | `pop_nh_intersection_density` | `local_nh_intersection_density` (grid_cell) | same |
| 5.5 | `pop_walkability` | `local_walkability` (grid_cell) | same |

**Decorator skeleton (5.5):**

```text
@indicator(
    slug="pop_walkability",
    name="Population-weighted city walkability",
    computation_kind="composite",
    result_grain="region",
    value_type="numeric",
    aggregation_method="none",            # already aggregated to region
    inputs={
      "cell_walkability": IndicatorResultInput(
          dependency_indicator_slug="local_walkability",
          grouped_by="region",            # direct parent relationship (grid_cell.parent_type_slug='region')
      ),
      "cell_population": ObservationInput(
          attribute_key="population_total_2020",
          feature_type_slug="grid_cell",
          grouped_by="region",
      ),
    },
)
```

The two grouped inputs share the same grouping key, so the kernel receives aligned `dict[region_id, list[(value, weight)]]` and computes a population-weighted mean per region.

## Indicator-to-loader chain summary

For each indicator family, the chain of producing loaders that must run before it:

```text
Family 1 → AccessibilityLoader (which depends on
              SamplePointLoader → OsmLoader (pedestrian_network, destinations,
                                              public_open_space)
              + RasterGridLoader (population per grid_cell, for items 1.6–1.8 only:
                                                          + GtfsLoader)
Family 2 → AccessibilityLoader (population observations, intersection observations)
Family 3 → Family 1 + Family 2 results (no new loaders)
Family 4 → Family 1 + Family 2 results (no new loaders)
Family 5 → Family 4 results + RasterGridLoader (population per grid_cell)
```

The DAG planner ([`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md), "Planner contract") resolves this automatically from `indicator_input` and `indicator_dependency` rows synced from the catalog.

## Coverage check (every input traces to a producer)

| Input named above | Producer (loader / indicator) | Producer doc'd |
|---|---|---|
| `distance_to_nearest_<category>_m` (5 categories) | `AccessibilityLoader` derive step over OSM destinations | [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), `AccessibilityLoader` |
| `distance_to_nearest_pt_stop_m` + headway-filtered variants | `AccessibilityLoader` over `GtfsLoader` outputs | same |
| `population_within_1000m_network_per_sqkm` | `AccessibilityLoader` zonal-network aggregation over `population_per_sqkm` observations | same |
| `intersection_density_within_1000m_network_per_sqkm` | `AccessibilityLoader` (intersections derived inside the loader as `pedestrian_network_node` rows of degree ≥ 3) | [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), `AccessibilityLoader` |
| `population_total_<year>` per grid_cell | `RasterGridLoader` per-pixel observation step | [`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md) |
| `pt_stop_median_headway_min_<period>` per pt_stop | `GtfsLoader.compute_headway` step | [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), `GtfsLoader` |
| `walkability_z_reference` (benchmark mean/sd) | App-catalog reference benchmark dataset (Layer A) | [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), "App catalog" |
| `feature_relationship` rows (sample_point → grid_cell, grid_cell → region) | `SamplePointLoader` writes the first; `GridLoader` writes the second; closure maintained automatically | [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), `CuratedWriteBatch` |

Every input listed in this catalog has a documented producer. No orphaned dependencies.

## Open extensions (post-v1)

- **NDVI / greenness** (sample-point and aggregations): adds a `NdviLoader` reading bundled satellite COGs; same kernel pattern as Families 1–5.
- **Air quality** (PM2.5 exposure): adds an `AirQualityLoader`; sample-point exposure observations + Family 4/5 aggregations.
- **Equity overlays** (income/age decile breakdowns): adds `ObservationInput` for socio-demographic attributes per grid_cell; reuses Family 4/5 patterns with a `grouped_by` extension.

These are listed for clarity of architectural extensibility; none ship in v1.

## Cross-references

- [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) — decorator signature, typed input DSL, kernel contract.
- [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) — planner / worker / `grouped_by` resolution / closure walk.
- [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md) — catalog sync.
- [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) — every loader producing the inputs above.
- [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) — `feature_relationship`, `feature_relationship_closure`, value-column-union invariant.
- [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), Layer A — bundled reference benchmark, default parameters.
