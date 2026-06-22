# Indicator Catalog (v1)

This document is the **canonical roster of v1 indicators**. Every entry names its slug, family, `result_grain`, declared inputs (with the loader/observation that produces them), upstream indicator dependencies, and aggregation method. It exists so the rest of the architecture can be checked from inside the docs: every input listed here must trace back to a loader output documented in [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) or to an upstream indicator listed below.

The contributor surface (decorator signature, kernel contract, anti-patterns) is in [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md). The runtime model is in [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md). The data model the inputs reference is in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).

The catalog is the v1 reference set carried over from the legacy GHSCI methodology (per Liu et al., the 25-city Lancet Global Health series). Every indicator below ships in v1 unless explicitly noted.

## Catalog at a glance

**52 indicators across nine rosters**, one unified set — there are **no `__legacy` twins**. The legacy↔modern method choice (binary vs soft-threshold access, sum vs weighted-mean daily-living, within-city vs benchmark walkability, ×100 percent vs fraction, two-node vs nearest-node snap, unique-cell-mean vs network-buffer density, 12 m intersection consolidation vs degree-≥3) is a **parameter** on each slug. **Defaults reproduce the published GHSCI 1000-city reporting methodology**, so out-of-the-box numbers match the reference table; the modern alternatives are opt-in parameter values (see the per-slug `parameters=` models). Each headline metric is exposed at all three grains (sample-point / grid / region):

> **Accessibility metrics are indicators, not a loader.** The per-sample-point
> network distances and neighbourhood densities (the multi-source Dijkstra) are a
> roster of **10 scalar `direct` producer indicators** in
> `indicators/builtins/accessibility.py` (`sp_distance_<x>_m` ×8 + the two
> `sp_local_nh_avg_*`), not a loader's observations. They read
> `FeatureInput("network"/"sample_point"/destination)` + `ObservationInput("population_total")`,
> rebuild the routable graph from the network sentinel, and run the Dijkstra/density
> (ported verbatim from the former `AccessibilityLoader`). Family 1/2 below became
> **`composite`** consumers of these producers via `IndicatorResultInput`.

| # | Family | Count | `result_grain` | Reads from |
|---|---|---|---|---|
| 0 | Accessibility producers (distance + density) | 10 | `sample_point` | network + sample_point + destination features (Dijkstra/density); `direct` |
| 1 | Sample-point access scores | 8 | `sample_point` | the `sp_distance_<x>_m` producer results (`composite`, `IndicatorResultInput`) |
| 2 | Local-neighbourhood densities | 2 | `sample_point` | the `sp_local_nh_avg_*` producers (the producers themselves; see roster 0) |
| 2-gc | Grid-cell composite densities | 2 | `grid_cell` | per-grid-cell mean of the sample-point density counterpart (`computation_kind="composite"`, `grouped_by="grid_cell"`) |
| 2-gc-d | Grid-cell direct population density | 1 | `grid_cell` | `RasterGridLoader` per-pixel population observations, read directly (`computation_kind="direct"`, pass-through, no aggregation) — `population_per_sqkm`, the population vertical slice ([`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md)) |
| 3 | Composite sample-point scores | 3 | `sample_point` | other indicators' results (`computation_kind="composite"`) |
| 4 | Grid-cell aggregations | 11 | `grid_cell` | sample-point indicator results via `grouped_by="grid_cell"` (direct parent relationship) |
| 5 | City-grain aggregations | 13 | `region` | grid-cell indicator results via `grouped_by="region"` (direct parent — `grid_cell.parent_type_slug='region'`) |
| 6 | City covariates | 4 | `region` | region feature + network / sample_point / grid-cell observations (`direct`, kernel-side clip to the unbuffered analysis region) |

Roster 2 is not additive — its two slugs **are** the roster-0 density producers (listed twice for family clarity). Distinct total: sample_point 21 (10 + 8 + 3) + grid_cell 14 (2 + 1 + 11) + region 17 (13 + 4) = **52**.

All sample-point and grid-cell indicators are reusable across cities; city-grain indicators are population-weighted means (covariates are city-level reporting fields).

`grouped_by` resolution for Family 4 + 5 is a **direct** parent-relationship lookup (one closure level), not a transitive closure walk: `sample_point.parent_type_slug='grid_cell'` and `grid_cell.parent_type_slug='region'`. The transitive closure-walk primitive in `10_INDICATOR_EXECUTION.md` §"`grouped_by` resolution" is implemented for spec completeness but no v1 indicator currently uses it.

## Family 1 — Sample-point access scores (8, `composite`)

Accessibility scoring of the upstream **distance producer** result against a fixed distance threshold (default 500 m network distance), via `AccessScoreParams.scoring`. **Default `binary`** (published GHSCI v0): `1` if the nearest destination is within `threshold_m`, else `0`. Opt-in `soft_threshold` (Higgs et al. 2019): `score = 1 / (1 + exp(slope * (distance_m - threshold_m) / threshold_m))`, slope default = 5. Each is `computation_kind="composite"` reading its producer via `IndicatorResultInput(projection="values_with_nulls")` so an origin that exists but can't reach the destination arrives as `None`; both scorers map `None → 0` (the "unify on 0" rule — counted in the grid mean).

| # | Slug | `value_type` | Reads distance producer | Notes |
|---|---|---|---|---|
| 1.1 | `sp_access_fresh_food_market_score` | `numeric` (0–1) | `sp_distance_fresh_food_market_m` | category = `fresh_food_market` |
| 1.2 | `sp_access_convenience_score` | `numeric` (0–1) | `sp_distance_convenience_m` | category = `convenience` |
| 1.3 | `sp_access_pt_osm_any_score` | `numeric` (0–1) | `sp_distance_public_transport_osm_m` | OSM-tagged stops, any mode |
| 1.4 | `sp_access_public_open_space_any_score` | `numeric` (0–1) | `sp_distance_public_open_space_any_m` | any size |
| 1.5 | `sp_access_public_open_space_large_score` | `numeric` (0–1) | `sp_distance_public_open_space_large_m` | ≥ 1.5 ha (configurable) |
| 1.6 | `sp_access_pt_gtfs_any_score` | `numeric` (0–1) | `sp_distance_pt_stop_m` | any GTFS-derived stop |
| 1.7 | `sp_access_pt_gtfs_freq_30_score` | `numeric` (0–1) | `sp_distance_pt_stop_headway_le_30_m` | headway ≤ 30 min |
| 1.8 | `sp_access_pt_gtfs_freq_20_score` | `numeric` (0–1) | `sp_distance_pt_stop_headway_le_20_m` | headway ≤ 20 min |

**Decorator skeleton (representative — applies to all 8):**

```text
@indicator(
    slug="sp_access_fresh_food_market_score",
    name="Sample-point access to fresh food market",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric", unit="score_0_1",
    valid_min=0.0, valid_max=1.0,
    aggregation_method="mean",
    inputs={
      "distance_m": IndicatorResultInput(
          dependency_indicator_slug="sp_distance_fresh_food_market_m",
          projection="values_with_nulls",
      ),
    },
    parameters=AccessScoreParams,   # scoring (default "binary"), threshold_m, slope
)
```

`AccessScoreParams` Pydantic model carries `threshold_m: int = 500` and `slope: float = 5.0`; defaults are app-catalog values, project may override.

## Family 2 — Local-neighbourhood densities (2, `direct` producers)

These ARE the density producer indicators (roster 0): per-sample-point neighbourhood density within a network buffer (default radius = 1000m), computed by bounded Dijkstra over the network (default radius = 1000m).

| # | Slug | `value_type` | Computes |
|---|---|---|---|
| 2.1 | `sp_local_nh_avg_pop_density` | `numeric` (people/km²) | population (from `population_total` on `grid_cell`, split over the cell's network nodes) summed over the buffer-reachable set / disc area |
| 2.2 | `sp_local_nh_avg_intersection_density` | `numeric` (intersections/km²) | intersections in the buffer-reachable set / disc area. Default: `consolidate_intersections` clusters at the published 12 m `intersection_count_tolerance_m`; degree-≥3 nodes is opt-in (`intersection_count_tolerance_m=None`). Density formula default `unique_cell_mean`; sample-point snap default `two_node_interpolation` |

Both have `computation_kind="direct"`, `aggregation_method="mean"`. Inputs: `FeatureInput("network"/"sample_point"/"grid_cell")` + `ObservationInput("population_total","grid_cell")`. The buffer radius + formula + intersection tolerance are per-project `DensityProducerParams` mapped from `project_config.accessibility` via the indicator-parameter channel (see `10_INDICATOR_EXECUTION.md`).

> **Authoring note — rollups are generated.** Families 2-gc, 4, and 5 below are all
> *rollups*: a coarser-grain indicator is the finer grain **aggregated up** — a
> *derived indicator* (`grid_cell` = mean of `sample_point`; `region` =
> population-weighted mean of `grid_cell`). They are no longer hand-authored across
> three parallel modules. They are **generated from one declared table** —
> `indicators/builtins/_rollups.py` (`ROLLUPS` → the `@indicator` registry, reusing
> the existing aggregation kernels + the declarative
> `IndicatorResultInput(grouped_by=…, aggregation=…)` the worker already executes).
> The rosters below document the resulting catalog (unchanged slugs/grains/units);
> the `ROLLUPS` table is the source of truth, and `tests/unit/test_rollup_catalog_snapshot.py`
> pins the catalog contract byte-for-byte. Direct grid/region indicators that are
> **not** aggregations (`population_per_sqkm`, `pop_per_sqkm`, the region covariates)
> stay hand-authored — a rollup changes only the grain, never the quantity.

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
| 3.1 | `sp_access_pt_any_score` | `sp_access_pt_osm_any_score`, `sp_access_pt_gtfs_any_score` (optional) | element-wise skipna `max` (whichever PT source scores higher; falls back to OSM-only when GTFS is absent) |
| 3.2 | `sp_daily_living_score` | `sp_access_fresh_food_market_score`, `sp_access_convenience_score`, `sp_access_pt_any_score` (+ `sp_access_public_open_space_any_score` only under `weighted_mean`) | `DailyLivingParams.formula`: **default `sum`** of the three binary components (range 0–3, published); opt-in `weighted_mean` of four components (equal 0.25 weights, configurable) |
| 3.3 | `sp_walkability_index` | `sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`, `sp_daily_living_score` (+ benchmark obs only under `benchmark`) | sum of z-scores. `WalkabilityParams.reference`: **default `within_city`** (z vs this city's own mean/sd, published); opt-in `benchmark` (z vs the bundled 25-city Liu et al. reference, Layer A) |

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
          required=False),                     # read only when reference="benchmark"
    },
    parameters=WalkabilityParams,   # reference (default "within_city")
)
```

Under the default `reference="within_city"` the kernel needs no benchmark — it z-scores against this city's own sample-point mean/sd. The optional `benchmark` input (`required=False`) is read only under `reference="benchmark"`: the `benchmark` feature_type is a synthetic single-feature row created at app init from the bundled `data_source` row with `integration_role='reference_benchmark'`, carrying mean/sd per component as observations.

## Family 4 — Grid-cell aggregations (11)

`grouped_by="grid_cell"` on a sample-point indicator-result input. The worker resolves containment relationships (sample_point → grid_cell, `relationship_kind="spatial_containment"`) and hands the kernel `dict[grid_cell_id, list[ResultRow]]`. The `pct_access_*` aggregations carry `AggregationOutputParams.output`: **default `percent`** (grouped mean ×100, `unit="percent_0_100"`, `valid_max=100`, published); opt-in `fraction` ([0, 1]).

| # | Slug | Aggregates (sample-point indicator) | Aggregation |
|---|---|---|---|
| 4.1 | `pct_access_500m_fresh_food_market_score` | `sp_access_fresh_food_market_score` | mean ×100 ⇒ % accessible |
| 4.2 | `pct_access_500m_convenience_score` | `sp_access_convenience_score` | mean ×100 |
| 4.3 | `pct_access_500m_pt_any_score` | `sp_access_pt_any_score` | mean ×100 |
| 4.4 | `pct_access_500m_pt_osm_any_score` | `sp_access_pt_osm_any_score` | mean ×100 |
| 4.5 | `pct_access_500m_pt_gtfs_any_score` | `sp_access_pt_gtfs_any_score` | mean ×100 |
| 4.6 | `pct_access_500m_pt_gtfs_freq_30_score` | `sp_access_pt_gtfs_freq_30_score` | mean ×100 |
| 4.7 | `pct_access_500m_pt_gtfs_freq_20_score` | `sp_access_pt_gtfs_freq_20_score` | mean ×100 |
| 4.8 | `pct_access_500m_public_open_space_any_score` | `sp_access_public_open_space_any_score` | mean ×100 |
| 4.9 | `pct_access_500m_public_open_space_large_score` | `sp_access_public_open_space_large_score` | mean ×100 |
| 4.10 | `local_daily_living` | `sp_daily_living_score` | mean (index, 0–3; not scaled) |
| 4.11 | `local_walkability` | `sp_walkability_index` | mean (unbounded index; not scaled) |

The two grid-cell direct densities (`local_nh_population_density`, `local_nh_intersection_density`) are their own roster (Family 2-gc above); they are NOT counted in Family 4 because Family 4 is `grouped_by` aggregations of sample-point indicator results.

## Family 5 — City-grain aggregations (13)

`grouped_by="region"` on a grid-cell indicator-result input. Because `grid_cell.parent_type_slug='region'`, this is a **direct** parent relationship lookup (depth=1) — the worker reads current relationships from `curated.feature_relationship` for kind=`spatial_containment`, child_type_slug=`grid_cell`, and groups by `parent_feature_id`. No closure walk is required.

All five are **population-weighted means** — the kernel weights each grid cell's value by its `population_total` observation. The population observation is read as a sibling `ObservationInput` keyed by the same grid_cell id.

| # | Slug | Aggregates | Weight |
|---|---|---|---|
| 5.1 | `pop_pct_access_500m_fresh_food_market_score` | `pct_access_500m_fresh_food_market_score` (grid_cell) | `population_total` per grid_cell |
| 5.2 | `pop_pct_access_500m_convenience_score` | `pct_access_500m_convenience_score` | same |
| 5.3 | `pop_pct_access_500m_pt_any_score` | `pct_access_500m_pt_any_score` | same |
| 5.4 | `pop_pct_access_500m_pt_osm_any_score` | `pct_access_500m_pt_osm_any_score` | same |
| 5.5 | `pop_pct_access_500m_pt_gtfs_any_score` | `pct_access_500m_pt_gtfs_any_score` | same |
| 5.6 | `pop_pct_access_500m_pt_gtfs_freq_30_score` | `pct_access_500m_pt_gtfs_freq_30_score` | same |
| 5.7 | `pop_pct_access_500m_pt_gtfs_freq_20_score` | `pct_access_500m_pt_gtfs_freq_20_score` | same |
| 5.8 | `pop_pct_access_500m_public_open_space_any_score` | `pct_access_500m_public_open_space_any_score` | same |
| 5.9 | `pop_pct_access_500m_public_open_space_large_score` | `pct_access_500m_public_open_space_large_score` | same |
| 5.10 | `pop_daily_living` | `local_daily_living` | same |
| 5.11 | `pop_nh_pop_density` | `local_nh_population_density` | same |
| 5.12 | `pop_nh_intersection_density` | `local_nh_intersection_density` | same |
| 5.13 | `pop_walkability` | `local_walkability` | same |

The `pop_pct_access_*` aggregations are population-weighted means of the already-percent Family-4 grid values (no re-scaling), so they inherit `unit="percent_0_100"`, [0, 100].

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
          attribute_key="population_total",
          feature_type_slug="grid_cell",
          grouped_by="region",
      ),
    },
)
```

The two grouped inputs share the same grouping key, so the kernel receives aligned `dict[region_id, list[(value, weight)]]` and computes a population-weighted mean per region.

## Family 6 — City covariates (4, `direct`, `region` grain)

Region-level reporting fields that accompany the headline metrics in the published GHSCI outputs (`indicators/builtins/covariates.py`). Each is `computation_kind="direct"` at `result_grain="region"` and **clips to the unbuffered analysis region** (legacy `urban_study_region`): the underlying features are computed over the buffered acquisition extent for edge fairness, so a flat all-features count would wrongly include buffer-only ones.

| # | Slug | Inputs | Computation |
|---|---|---|---|
| 6.1 | `pop_per_sqkm` | `FeatureInput("region")` + `ObservationInput("population_total", grid_cell, grouped_by="region")` | Σ grid-cell population (grouped via the unbuffered grid_cell→region edge — inherits the grid clip) / region geodesic area |
| 6.2 | `intersection_count` | `FeatureInput("region")` + `FeatureInput("network")` | intersections inside the region. `IntersectionCountParams.intersection_count_tolerance_m` default 12 m (consolidate clusters); reproject region → network CRS and count nodes inside |
| 6.3 | `intersections_per_sqkm` | `FeatureInput("region")` + `FeatureInput("network")` | `intersection_count` / region geodesic area |
| 6.4 | `urban_sample_point_count` | `FeatureInput("region")` + `FeatureInput("sample_point")` + `FeatureInput("network")` | count of sample-point origins inside the region (sample points are in the network metric CRS; reproject the region to match) |

`FeatureInput` grouping is unsupported (`idl.py`), so 6.2–6.4 clip with a kernel-side geometric containment test rather than `grouped_by`; the intersection flag computation is the shared `accessibility._compute_intersection_flags` reused by the density producers.

## Indicator-to-producer / loader chain summary

The accessibility Dijkstra is no longer a loader — it is the roster-0 producer
indicators. The chain that must run before each family:

```text
Ingest loaders (apply run): Region, RasterGrid, Osm, Network, SamplePoint, Poi,
                            OpenSpace (+ Gtfs when transit configured) — produce
                            the curated features the producers consume.
Roster 0 (compute run) → the accessibility producer indicators (sp_distance_*_m,
              sp_local_nh_avg_*): read network + sample_point + destination
              features + population_total observations; run the Dijkstra/density.
Family 1 → its sp_distance_*_m producer result (IndicatorResultInput)
Family 2 → IS roster 0 (the sp_local_nh_avg_* producers)
Family 3 → Family 1 + Family 2 results (no new producers)
Family 4 → Family 1 + Family 2 results grouped to grid_cell
Family 5 → Family 4 results grouped to region + RasterGridLoader population
Family 6 → region + network/sample_point features + population_total (direct,
              region-clipped covariates; no new producers)
```

The DAG planner ([`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md), "Planner contract") resolves this automatically: the producers' `FeatureInput`/`ObservationInput` leaves are satisfied by the ingest chain's `produces_*`, and the `IndicatorResultInput` edges topologically order producers before their consumers.

## Coverage check (every input traces to a producer)

| Input named above | Producer (loader / indicator) | Producer doc'd |
|---|---|---|
| `distance_to_nearest_<category>_m` (5 categories) | `sp_distance_<category>_m` producer indicators (in-kernel Dijkstra over OSM destinations) | this doc, roster 0 / `accessibility.py` |
| `distance_to_nearest_pt_stop_m` + headway-filtered variants | `sp_distance_pt_stop_m`, `sp_distance_pt_stop_headway_le_30_m`, `sp_distance_pt_stop_headway_le_20_m` producer indicators (over `GtfsLoader` outputs) | this doc, roster 0 / `accessibility.py` |
| `population_within_1000m_network_per_sqkm` | `sp_local_nh_avg_pop_density` producer indicator (zonal-network aggregation over `population_total` observations) | this doc, roster 0 / `accessibility.py` |
| `intersection_density_within_1000m_network_per_sqkm` | `sp_local_nh_avg_intersection_density` producer indicator (intersections derived in-kernel as graph nodes of degree ≥ 3) | this doc, roster 0 / `accessibility.py` |
| `population_total` per grid_cell | `RasterGridLoader` per-pixel observation step | [`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md) |
| `pt_stop_median_headway_min_<period>` per pt_stop | `GtfsLoader.compute_headway` step | [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), `GtfsLoader` |
| `walkability_z_reference` (benchmark mean/sd) | App-catalog reference benchmark dataset (Layer A) | [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), "App catalog" |
| `feature_relationship` rows (sample_point → grid_cell, grid_cell → region) | `SamplePointLoader` writes the first; `RasterGridLoader` writes the second; transitive descendants/ancestors recomputed on read | [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), `CuratedWriteBatch` |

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
- [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) — `feature_relationship`, transitive containment reads (recompute-on-read), value-column-union invariant.
- [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), Layer A — bundled reference benchmark, default parameters.
