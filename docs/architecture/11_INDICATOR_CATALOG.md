# Indicator Catalog (v1)

This document explains the **methodology** behind the v1 indicators — what each family computes, which published choice is the default, and which alternatives are opt-in parameters.

**There is deliberately no roster here.** Slug, grain, computation kind, unit, valid range, parameter model and declared inputs are all declared on `@indicator` and held by `indicator_registry`; a Markdown copy would be a second source of truth with nothing to enforce it, and it drifted (46 listed against 49 registered) for exactly that reason. See [Reading the roster](#reading-the-roster) for where to get the live list.

The contributor surface (decorator signature, typed input DSL, kernel contract, anti-patterns) is in [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md). The runtime model is in [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md). The data model the inputs reference is in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).

The catalog is the v1 reference set carried over from the legacy GHSCI methodology, as used in the 25-city study of the Lancet Global Health series (Boeing et al., *Using open data and open-source software to develop spatial indicators of urban design and transport features for achieving healthy and sustainable cities*, *Lancet Global Health* 2022, DOI `10.1016/S2214-109X(22)00072-9`).

## One unified set, method as parameter

There are **no `__legacy` twins**. The legacy↔modern method choice (binary vs soft-threshold access, sum vs weighted-mean daily-living, within-city vs benchmark walkability, ×100 percent vs fraction, two-node vs nearest-node snap, 12 m intersection consolidation vs degree-≥3) is a **parameter** on each slug. **Defaults reproduce the published GHSCI 1000-city reporting methodology**, so out-of-the-box numbers match the reference table; the modern alternatives are opt-in parameter values. Per-project overrides flow through `indicators.overrides[<slug>]` ([`settings/indicators.py`](../../src/ghsci/settings/indicators.py)); `indicators.disabled` skips a slug entirely.

Where the kernels live:

| Module (`src/ghsci/indicators/builtins/`) | Contains |
|---|---|
| [`destinations.py`](../../src/ghsci/indicators/builtins/destinations.py) | **the destination registry**: every destination the catalog measures, one `Destination` row each (key, feature filter, copy, and which measures apply), plus the slug pattern of every family member. Data only |
| [`accessibility.py`](../../src/ghsci/indicators/builtins/accessibility.py) | the `direct` distance + neighbourhood-density producers (the per-sample-point Dijkstra core that used to be `AccessibilityLoader`), one distance per routed registry row |
| [`access_scores.py`](../../src/ghsci/indicators/builtins/access_scores.py) | the sample-point access scores, one per routed registry row |
| [`grid_accessibility.py`](../../src/ghsci/indicators/builtins/grid_accessibility.py) | population-independent grid origins, distances and public grid accessibility scores, one per routed registry row |
| [`composites.py`](../../src/ghsci/indicators/builtins/composites.py) | `sp_access_pt_any_score`, `sp_daily_living_score`, `sp_walkability_index`, and the grid walkability-relative-to-25-cities set (`all_cities_walkability`, its three `z_*` terms, and the threshold and median flags of the `REFERENCE_FLAGS` table) |
| [`city_profile.py`](../../src/ghsci/indicators/builtins/city_profile.py) | the city profile at both grains: area and population, every **point count** (the `POINT_COUNTS` table: intersections, sample points, one per counted registry row) and every **ratio** (the `RATIOS` table: population density, intersection density, destinations per km² and per 10,000 people) |
| [`_rollups.py`](../../src/ghsci/indicators/builtins/_rollups.py) | every `grid_cell` + `region` rollup, generated from the `ROLLUPS` table |
| [`custom_areas.py`](../../src/ghsci/indicators/builtins/custom_areas.py) | the indicators of the user's own polygons, generated from `ROLLUPS` and the sample-point bases |
| [`_spatial_ops.py`](../../src/ghsci/indicators/builtins/_spatial_ops.py) | the shared spatial primitives (network CRS, analysis region, cell polygons, point-in-polygon counts by an explicit DE-9IM predicate, cell and region area), one copy each |

**Adding a destination is one row in the registry.** A routed row (`access=`) gets
its distance, sample-point score, grid score and regional share; a counted POI row
(`count_noun=`) gets its grid and regional counts, its density per km² and per
10,000 people. A new POI category also needs its OpenStreetMap rule in
`loaders/data/who_destinations.yaml`.

**Every indicator has one topic,** its `category` (`indicators._metric_labels.Topic`:
access, walkability, density, destinations, city profile, in display order). The
portal, Settings › Indicators and the run timeline group by it, and
`GET /api/v1/catalog/enums` serves each topic's heading in the reader's language.

> **Accessibility metrics are indicators, not a loader.** Generic accessibility
> derives origins from every grid cell in memory and writes direct grid results.
> The specialised per-sample-point network distances and neighbourhood densities are
> scalar `direct` producer indicators in `accessibility.py`, not a loader's
> observations. They read `FeatureInput("network"/"sample_point"/destination)` +
> `ObservationInput("population_total")`, rebuild the routable graph from the
> network sentinel, and run the Dijkstra/density (ported verbatim from the former
> `AccessibilityLoader`). The access scores are **`composite`** consumers of these
> producers via `IndicatorResultInput`.

## Reading the roster

Ask the code, in whichever form suits the question:

| Question | Where |
|---|---|
| Which indicators exist, with units, bounds, parameter schemas and grains? | `GET /api/v1/catalog/metrics` — the registry projected as metric families (one conceptual indicator across its grains, with the preferred display grain) |
| Which will *this* project compute, and which already have results? | `GET /api/v1/projects/{project_id}/indicators` — the same registry joined with computed status. Always readable, even while an indicator run holds the project DB |
| The full specs in-process | `indicator_registry.all_specs()` after importing `ghsci.indicators.builtins`; `.to_manifest()` for the catalog-sync projection |
| The kernels themselves | the modules in the table above |

The registry list is the app-wide catalog; **what a given project computes is a subset of it**. The planner's feasibility pass drops any chain whose declared inputs cannot be produced — a project with no GTFS feed leaves the whole transit-access chain unscheduled rather than writing null rows — and `indicators.disabled` removes slugs outright. Only the per-project endpoint answers "what will actually run here".

Every `IndicatorResultInput` names a slug in the same registry, and every `FeatureInput` / `ObservationInput` leaf is produced by a loader documented in [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md). That closure is what makes the catalog schedulable, and the planner enforces it — this document asserting it would prove nothing.

## Method notes

### Generic grid accessibility

Each public `pct_access_*` indicator derives one origin from every AOI grid
cell, connects it to the active mode-specific network, and computes and scores
the nearest destination in one fused pass. It has no population or
`sample_point` input; unreachable origins are explicit zeroes.
Population appears only in the `pop_pct_access_*` regional rollup. See
[`ACCESSIBILITY_ANALYSIS_PIPELINE.md`](ACCESSIBILITY_ANALYSIS_PIPELINE.md).

### Distance + density producers (`direct`, `sample_point`)

`sp_distance_<destination>_m` is the network distance from each sample point to the nearest destination of its category, by bounded multi-source Dijkstra over the pedestrian network. The destinations — category filters, size thresholds, headway cutoffs — are the routed rows of the registry ([`destinations.py`](../../src/ghsci/indicators/builtins/destinations.py)), whose filters are byte-identical to the former loader's destination table so the ported Dijkstra produces identical distances. A `Destination` is also the key of the run-scoped nearest-destination search, so a destination's grid and sample-point producers share one Dijkstra.

`sp_local_nh_avg_pop_density` and `sp_local_nh_avg_intersection_density` are the **mean of the densities of the grid cells reachable** within a network buffer (default radius 1000 m, Higgs et al. 2019), by bounded Dijkstra over the pedestrian network (`unique_cell_mean`). Intersections: `consolidate_intersections` clusters at the published 12 m `intersection_count_tolerance_m`; degree-≥3 nodes is opt-in (`intersection_count_tolerance_m=None`); sample-point snap defaults to `two_node_interpolation`.

The GTFS chain (`sp_distance_pt_gtfs_any_m` and the two headway-filtered variants) declares `pt_stop` as a **required** destination type. A project with no GTFS therefore leaves that whole chain *unscheduled* rather than writing null rows. (The sample-point distances and scores for the headway cutoffs (`sp_distance_pt_gtfs_freq_{30,20}_m`, `sp_access_pt_gtfs_freq_{30,20}_score`) and for large public open space (`sp_distance_public_open_space_large_m`, `sp_access_public_open_space_large_score`) were removed in the 2026-09 orphan cut and are back, because legacy GHSCI's grid access is the mean of the sample-point scores of each cell and these are the eight categories it scores.)

The green space chain (`sp_distance_large_public_green_space_m`, its score, grid access and regional share) routes to the open spaces of at least 1 ha whose `ndvi_green` observation is 1, which only `GreennessLoader` writes, so it is unscheduled when no year's scenes give a clear pixel. The same holds for green cover (`grid_green_cover_pct`, `green_cover_pct`, from `green_share`) and for the green index (`grid_green_index`, `green_index`: `ndvi_mean` as measured, from -1 to 1, on the cells and on the region's own pixels). ADR 0019; legacy's names, from its `earth-engine` branch.

The urban heat chain (ADR 0019) starts from `UrbanHeatLoader`'s observations, which every project's data preparation writes. Ten direct grid indicators publish the inputs as they stand. `urban_heat_exposure_index`, `urban_heat_sensitivity_index` and `urban_heat_adaptive_capability_index` read them directly and take the mean of their 0 to 100 scores, one row of `HEAT_INPUTS` per input. Seven inputs score on the city's range, from the cells inside the region at least `heat_min_land_share` valid; the child dependency ratio, SHDI and IMR on a fixed 0 to 100. `urban_heat_guhvi` is the mean of the three, for a cell that has all three; `urban_heat_guhvi_class` its exact quintile among the cells inside the region; `pct_urban_heat_guhvi_class_5_most_vulnerable` is 100 in class 5. `pct_urban_heat_guhvi_measured` is 100 for a cell with an index and 0 for one without: a cell with no temperature (Landsat's fixed gaps over dry land) has no index and none is filled in, so its regional figure, "People with a heat index", says how much of the city the index speaks for. Without a deployment's GRDI copy, adaptive capability and everything after it are unscheduled. Each but the class has a population-weighted regional figure (`pop_*`) and a custom-area twin. Legacy's names, from its `earth-engine` branch; legacy's sample-point grain is not kept, because a cell's value is the point's.

### Access scores (`composite`, `sample_point`)

Each scores its upstream distance producer against a fixed threshold (default 500 m network distance), via `AccessScoreParams.scoring`. **Default `binary`** (published GHSCI v0): `1` if the nearest destination is within `threshold_m`, else `0`. Opt-in `soft_threshold` (Higgs et al. 2019): `score = 1 / (1 + exp(slope * (distance_m - threshold_m) / threshold_m))`, slope default 5.

The producer is read via `IndicatorResultInput(projection="values_with_nulls")` so an origin that exists but can't reach the destination arrives as `None`; both scorers map `None → 0` (the "unify on 0" rule — counted in the grid mean). One exception, under `legacy_v4_16` only (`absent_category_score = "nan"`, decision D8): when NO origin reaches the destination the whole score is null, as legacy's `binary_access_score` returns that column as NaN; the composites below then leave that score out (`sp_daily_living_score` adds the scores that exist, `sp_access_pt_any_score` takes the larger of the two that exist). `AccessScoreParams` carries `threshold_m: int = 500` and `slope: float = 5.0`; defaults are app-catalog values, project may override.

### Sample-point composites

| Slug | Formula |
|---|---|
| `sp_access_pt_any_score` | element-wise skipna `max` of the OSM and GTFS PT scores (whichever source scores higher; falls back to OSM-only when GTFS is absent — hence the optional `gtfs` input) |
| `sp_daily_living_score` | `DailyLivingParams.formula`: **default `sum`** of the three binary components (range 0–3, published); opt-in `weighted_mean` of four components incl. public open space (equal 0.25 weights, configurable) |
| `sp_walkability_index` | sum of z-scores. `WalkabilityParams.reference`: **default `within_city`** (z vs this city's own mean/sd, published); opt-in `benchmark` (z vs the bundled 25-city Boeing et al. reference, Layer A) |

At grid grain, `all_cities_walkability` is legacy GHSCI's walkability relative to 25 cities: the sum of the z-scores of `local_nh_population_density`, `local_nh_intersection_density` and `local_daily_living` against the bundled 25-city mean and sd. Each term is published as well (`z_local_nh_population_density`, `z_local_nh_intersection_density`, `z_local_daily_living`, legacy's `z_<column>`), and the terms and the sum are generated from one table (`_Z_COMPONENTS`), so they cannot disagree on a component. `all_cities_walkability_above_median` / `_below_median` flag a cell 100 where that sum is strictly above / below the 25-city median, so a cell at the median is in neither; their population-weighted regional means (`pop_pct_all_cities_walkability_{above,below}_median`) are legacy's `walkability_{above,below}_median_pct`.

Under the default `reference="within_city"` the walkability kernel needs no benchmark — it z-scores against this city's own sample-point mean/sd. The optional `benchmark` input is read only under `reference="benchmark"`: the `benchmark` feature_type is a synthetic single-feature row created at app init from the bundled `data_source` row with `integration_role='reference_benchmark'`, carrying mean/sd per component as observations.

### Rollups (`composite`, `grid_cell` + `region`)

A rollup **is** a derived indicator: the coarser grain is the finer grain aggregated up, changing only the grain and never the quantity. They are not hand-authored across parallel modules — they are generated from one declared table, [`_rollups.py`](../../src/ghsci/indicators/builtins/_rollups.py) (`ROLLUPS` → the `@indicator` registry), reusing the existing aggregation kernels and the declarative `IndicatorResultInput(grouped_by=…, aggregation=…)` the worker already executes. `tests/unit/test_rollup_catalog_snapshot.py` pins the resulting catalog contract byte-for-byte.

- **`grid_cell` rollups** are retained for pedestrian sample-point composites and densities (`local_daily_living`, `local_walkability`, neighbourhood densities). Generic `pct_access_*` values are authored directly at grid grain and are not rollups (under `legacy_v4_16` the grid kernel reproduces legacy GHSCI's form, 100 × the mean of the cell's sample-point access scores over the cells that hold a point, from the same distances and the same score function as the sample-point scores; `pct_access_500m_pt_any_score` there reads `sp_access_pt_any_score` as a grouped mean).
- **`region` rollups** are **coverage-weighted population means** of the grid base: each cell's value is weighted by `population_total × analysis_region_overlap_fraction` (the share of the cell's people that its source pixels put inside the region), so a cell straddling the analysis-region boundary contributes only the people who live inside. Cells without a value are left out of both sums: the walkability family has values only in cells with a street sample point; under `v1`, a grid access cell with no usable street origin has none either. The two factors are multiplied at compute time, never stored pre-multiplied — a coverage-adjusted population observation would go stale the moment a scenario overrode `population_total`. Every region-grain row is stamped with that boundary-allocation assumption in `lineage_json`. Under `legacy_v4_16` (S4.1) the weight is the cell's whole population (`population_border_cells = "whole"`: no multiplier) and a cell without a value keeps its people in the denominator (`regional_mean_missing_cells = "count_weight"`: legacy's `(pop_est * value).sum() / pop_est.sum()`); a group with no valued cell still has no row, as legacy's all-NaN column gives NaN, and the row's lineage says so. The `pop_pct_access_*` rollups weight the already-percent grid values (no re-scaling), so they inherit `unit="percent_0_100"`.
- **Unweighted `region` rollups** (S4.2, `Rollup.weighting="none"`): legacy's city table also holds the plain mean of the four `local_*` grid columns (`gdf_grid[extra_unweighted_vars].mean()`), every cell with a value counted once. They are `mean_nh_pop_density`, `mean_nh_intersection_density`, `mean_daily_living` and `mean_walkability` (`mean_` where the weighted figure has `pop_`), a plain grouped `mean` of the grid slug with no weight or multiplier input, under every methodology. They are a different quantity from the weighted ones, so each carries its own `metric_family` (its slug) and the portal lists it as a metric of its own ("… simple average"), not as a second city figure of the weighted metric (see METHODOLOGY_DECISIONS.md, "The city also has the plain mean of its map squares").

`grouped_by` resolution here is a **direct** parent-relationship lookup (one closure level), not a transitive closure walk: `sample_point.parent_type_slug='grid_cell'` and `grid_cell.parent_type_slug='region'`. The worker reads current relationships from `curated.feature_relationship` for kind=`spatial_containment` and groups by `parent_feature_id`. The transitive closure-walk primitive in [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) §"`grouped_by` resolution" is implemented for spec completeness but no v1 indicator uses it.

Grid and region indicators that are **not** aggregations (area, population, point counts and their ratios) are the city profile, in `city_profile.py`.

### City profile: area, population, counts and densities

`population_per_sqkm` is the cell's own population over its own area, `grid_population / grid_area_sqkm` — no aggregation. It is the population vertical slice's headline indicator and the first end-to-end indicator, resolved by the minimal `[RegionLoader, RasterGridLoader]` chain (see [`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md)). Its zoomed-out map blocks show the block's people per km² (`aggregation_method="mean"`: the cells are equal-area).

The module has two tables. Every count of points in an area, at both grains, is a `POINT_COUNTS` row, which states its own rule for a point on a shared cell edge (ADR 0021): one cell, drawn by `one_owner`, under the GHSCI method; under `legacy_v4_16` legacy's own predicates (`intersects`: both cells; `ST_Contains`: neither), kept bit for bit. Every quotient is a `RATIOS` row, one composite over two upstream results at one grain: `numerator / (denominator / scale)`, no row where the denominator is missing or not positive, rounded to a whole number only where the row's methodology field asks. The area and border-cell rules therefore live once, in `grid_area_sqkm`, `region_area_sqkm` and `region_population`, and every density inherits them; the area method is recorded in the lineage of those rows, not repeated on the ratio's.

The city-profile figures are the region- and grid-grain reporting fields that accompany the headline metrics in the published GHSCI outputs. Each **clips to the unbuffered analysis region** (legacy `urban_study_region`): the underlying features are computed over the buffered acquisition extent for edge fairness, so a flat all-features count would wrongly include buffer-only ones. `FeatureInput` grouping is unsupported ([`idl.py`](../../src/ghsci/indicators/idl.py)), so the network-derived counts clip with a kernel-side geometric containment test rather than `grouped_by`; the intersection-point computation is the shared `accessibility._intersection_points` reused by the density producers. `intersection_count` is the number of those points in the region polygon, its boundary included (`covers`, in `_region_intersections`); under `methodology: legacy_v4_16` it is the sum of the per-cell counts (`cell_intersection_counts`, the same as `grid_intersection_count`) over every grid cell that touches the region, counted whole, as legacy GHSCI's `SUM(p.intersection_count)` over `ST_Intersects(u.geom, p.geom)` (policy field `region_intersections`), and `intersections_per_sqkm` divides that count by the region area. `urban_sample_point_count` is the number of sample points inside the region polygon; under `legacy_v4_16` it is the sum of `grid_sample_point_count` over the cells the analysis keeps (policy field `region_sample_points`), as legacy GHSCI sums its grid summary, so a point in a cell with under a tenth inside is not counted; the indicator is then chained to the grid count (`computation_kind="composite"`, an optional input). `region_population` is the coverage-weighted sum of grid-cell population and equals `pop_per_sqkm × region_area_sqkm`; it is the same at every grid and level, because each boundary cell brings the people its source pixels put inside the region. `region_area_sqkm` is the area of the region polygon, water included: on the WGS84 ellipsoid, or, under `methodology: legacy_v4_16`, planar in the project's metric CRS as legacy's `ST_Area(geom) / 10^6` (policy field `region_area`; the region loader stamps it, `planar_area_km2`), which `pop_per_sqkm` and `intersections_per_sqkm` then divide by (see METHODOLOGY_DECISIONS.md, "The study region's area is the planar one, in the metric CRS"). Under `methodology: legacy_v4_16` both count every cell that touches the region whole, as legacy GHSCI's `Population estimate` does, and `pop_per_sqkm` is a whole number, as legacy stores it (policy fields `population_border_cells`, `population_density_integer`; see METHODOLOGY_DECISIONS.md, "A region's population counts its border cells by share").

The grid carries the same four reporting columns legacy keeps on each cell of its population grid, as `grid_cell` indicators of the same metric families (so the picker shows one metric with a map grid and a whole-city figure): `grid_area_sqkm` (the cell's own area, as stamped by the grid loader), `grid_population` (its `population_total`), `grid_intersection_count` (the consolidated intersection points in the cell, `0` where there are none; one on a cell edge is in one cell, drawn by `one_owner` in `_grid_intersections`, and under `legacy_v4_16` it is `ST_Contains`, boundary-exclusive, so in none) and `grid_intersections_per_sqkm` (that count over the cell's area). Which cell owns a point on a shared edge is the methodology field `grid_point_ownership` (`one_owner` or `legacy_predicates`). They exist under every methodology; the intersection pair needs the network and uses the same points and the same cell polygons as the neighbourhood densities (see METHODOLOGY_DECISIONS.md, "The grid cell's own area, population and intersections are indicators").

### Custom areas (`custom_area`)

The grain of the user's own polygons ([ADR 0020](../adr/0020-custom-area-grain.md)), scheduled only for a project with a file. An area is not a parent of grid cells, since a cell can sit in several, so nothing here uses `grouped_by`: the kernels read the areas and the cells or sample points, and work out which are in which from geometry, once per phase. Under `population_border_cells: "share"` (`legacy_v0`, the default, and `v1`) a cell's share is the one the custom-areas loader stored on the area, measured as the region's is ([ADR 0021](../adr/0021-one-cell-transfer-rule.md)): the share of the cell's people inside, from the source population pixels, for people, and the geodesic share of its area for land. Every area under `legacy_v4_16` gets `area(cell ∩ area) / area(cell)`, planar in the network's CRS, ADR 0020's rule. Either is capped at 1 as legacy caps it. Under the GHSCI method the loader stores the shares, reading the raster path and digest from the grid's `LoaderRunResult` (`params`, `source_content_sha256`) and measuring all the pieces in one `pieces_population` call; under `legacy_v4_16` it stores none. An area stored without them under the GHSCI method has none, and `_stored_shares` raises on it until the custom-areas loader runs again. Under `"share"` a cell a scenario adds has no stored share and is not counted: compute its share when scenarios open (scenario runs are refused today).

- `area_pop_*` is the twin of each population-weighted region rollup: `Σ(v·P·share) / Σ(P·share)`, through `grouped_population_weighted_mean`, so every rule of `_weights.py` holds. A cell's people split across its areas; its value does not. Legacy's `area_weighted` estimate.
- `area_pct_access_500m_*` and `area_local_*` are the plain mean of the sample points inside the area, legacy's `aggregation_source: point`. An area where nobody lives has these and no `area_pop_*`.
- `area_sqkm`, `area_population`, `area_grid_cell_count`, `area_sample_point_count`, `area_intersection_count` and the two ratios `area_pop_per_sqkm` and `area_intersections_per_sqkm` are the basics. Points follow one rule under every methodology (ADR 0021): `area_sample_point_count` counts a sample point on the area's edge (`covers`, `_points_in_areas`), so one on an edge two areas share is in both and the areas' counts can sum to more than the city's; the destination and intersection counts follow the file (`_area_point_counts`): when no pair of areas overlaps by more than 10 m on average and none is identical to another (`overlapping_areas`, `OVERLAP_MIN_WIDTH_M`) a point on an edge two areas share counts in one of them, drawn by `one_owner` (`owned_counts`), so the destination counts of a file that does not overlap add up to the city under every methodology, while the intersection counts add up only under the GHSCI method (`region_intersections="inside"`), because legacy GHSCI 4.16 counts the city's intersections over every touching cell (`touching_cells`); when some pair does overlap, a point counts in every area that `covers` it, so a district and its barrios each count their edges.

Legacy's `pop_est` stops at the cells of its grid table, those at least a tenth inside with a sample point; `area_population` counts every overlapping cell, under every methodology. Under `"share"`, the areas of a file that tiles the region add up to it: every cell's shares across the areas add up to its share of the region. Under `legacy_v4_16` they do not, because the region counts its border cells whole; nor do they when the file's areas overlap or leave part of the region out. The area summary (`GET …/area-summary`) says whether they do as `adds_up_to_region`, read from the results (`areas_add_up`): Σ `area_population` equals `region_population` within a relative 1e-6, and false until both have been computed. Its `shortfall` says why not (`areas_shortfall`), read from the sign of the gap: above the region's total, `overlap` when the file is flagged as overlapping (`file_overlaps`), else `edge_slivers` (thin slivers along shared edges, under the 10 m width rule, count their residents in both areas); below it, `border_cells_whole` when the methodology the results were computed with has `population_border_cells` `"whole"`, else `partial` (the area summary and the report both read the methodology recorded on the city population's result set, `results_methodology`); the report's about page and the Analysis areas panel word their note from it. `area_pop_all_cities_walkability` is the population-weighted mean of the cells' `all_cities_walkability` (the sum of three z-scores relative to 25 cities, unit `z_score`, no range), built through `_weighted_spec` like the three `area_pop_z_*` terms, so the report's walkability map can be drawn by area; it has no region twin and is not in `AREA_TWINS`. Green cover is `area_green_cover_pct`: 100 times the area's `green_share`, which `GreennessLoader` measures on the pixels over each area as it does over the region (`custom_areas` is its optional upstream); a year with nothing found retires every `green_share`, the areas' included, and a successful run without `custom_areas` leaves the areas' earlier values. `AREA_TWINS` names the per-person and per-km² figures, each with its region twin. The area summary gives each figure the Areas panel may offer a `copy_slug`, the indicator whose catalog copy reads it: the region twin, else, for a figure the report maps (`AREA_MAPS`), the grid indicator that map shows (`MAPS`), so `area_pop_all_cities_walkability` reads as `all_cities_walkability`. `region_slug` is the city figure to read it against, null without a twin. The rest, counts, populations, extents, z-scores and sample-point means, have no `copy_slug` and are not offered.

### Destination summaries

Legacy GHSCI's `_08_destination_summary` counts each destination category per grid cell and inside the study region. [`city_profile.py`](../../src/ghsci/indicators/builtins/city_profile.py) generates four indicators for each counted row of the destination registry ([`destinations.py`](../../src/ghsci/indicators/builtins/destinations.py)), a category of the `PoiLoader` taxonomy ([`who_destinations.yaml`](../../src/ghsci/loaders/data/who_destinations.yaml)) each (a test keeps the rows and the taxonomy in step):

| Slug | Grain | Quantity |
|---|---|---|
| `grid_dest_count_<key>` | `grid_cell` | destinations of the category in the cell (legacy `population_dest_summary`) |
| `dest_count_<key>` | `region` | destinations inside the unbuffered analysis region (legacy `urban_dest_summary.count`) |
| `dest_per_sqkm_<key>` | `region` | `dest_count_<key>` / `region_area_sqkm` (legacy `dest_per_sqkm`) |
| `dest_per_sqkm_per_10kpop_<key>` | `region` | `dest_per_sqkm_<key>` / (`region_population` / 10,000) (legacy `dest_per_sqkm_per_10kpop`) |

`<key>` is the category id, except the taxonomy's `pt_any`, which holds the OpenStreetMap stops only and is keyed `pt_osm_any` (the key the OpenStreetMap stop scores use), since `pt_any` in the access slugs means the best of GTFS and OpenStreetMap. A destination in a custom area is counted by the file (`_area_point_counts`, ADR 0021): once, on an edge two areas share in one of them (`owned_counts`), unless some pair of the file's areas overlaps, when it counts in every area that covers it (legacy's `ST_Intersects` counted it in each); the grid count runs in the cell polygons the intersection counts use. Every cell and the region emit a count, `0` included, where legacy's `GROUP BY` leaves an empty cell or an absent category out. The two densities divide by the city's own area and population figures, so they follow the methodology's area and border-cell rules without restating them. Which venues are destinations is the POI loader's: whether twin OSM elements of one venue merge is the project's `poi.conflation` (`none` by default, every element counted as in legacy), and how an element becomes a point is the methodology's `destination_osm_model`.

## Execution chain

```text
Ingest loaders (apply run): Region, RasterGrid, Osm, Network, SamplePoint, Poi,
                            OpenSpace (+ Gtfs when transit configured) — produce
                            the curated features the producers consume.
Grid access producers   → pct_access_*: read network + every grid cell +
                            destination features; route + score in one pass,
                            with no population/sample points
Pedestrian producers    → sp_distance_*_m, sp_local_nh_avg_*: read network +
                            sample_point + destination features + population_total
                            observations; run the Dijkstra/density.
Access scores           → their sp_distance_*_m producer (IndicatorResultInput)
Sample-point composites → access-score + density-producer results
grid_cell rollups       → pedestrian sample-point results grouped to grid_cell
region rollups          → grid_cell results grouped to region + population weights
Covariates              → region + network/sample_point features + population_total
                            (direct, region-clipped; no new producers)
Destination summaries   → poi features (+ region / grid cells, network CRS); the
                            densities then read dest_count_* + region_area_sqkm +
                            region_population
```

The DAG planner ([`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md), "Planner contract") resolves this automatically: the producers' `FeatureInput`/`ObservationInput` leaves are satisfied by the ingest chain's `produces_*`, and the `IndicatorResultInput` edges topologically order producers before their consumers.

## Where results are written

Catalog sync (`indicator_registry.to_manifest()` → `IndicatorCatalogRepository.sync`) writes the roster above into `curated.indicator_definition` / `indicator_input` / `indicator_dependency`. Computed values land in `curated.indicator_result_set` (one per slug per run) and `curated.indicator_result` (value-column-union), in the per-project DuckDB at `<data_dir>/projects/<project_id>/project.duckdb`. DDL: [`0006_indicator_catalog.sql`](../../src/ghsci/migrations/v1/project/0006_indicator_catalog.sql); read surface: `serving.indicator_definition_v`, `serving.indicator_result_current_v`, `serving.indicator_result_compare_v` ([`0007_serving_views.sql`](../../src/ghsci/migrations/v1/project/0007_serving_views.sql)). A value outside its declared `valid_min`/`valid_max` is persisted with `quality_flag='suspect'` rather than failing the run ([`_result_writer.py`](../../src/ghsci/indicators/_result_writer.py)).

## Open extensions (post-v1)

- **NDVI / greenness** (sample-point and aggregations): adds an `NdviLoader` reading bundled satellite COGs; same kernel pattern as the existing producer → score → rollup chain.
- **Air quality** (PM2.5 exposure): adds an `AirQualityLoader`; sample-point exposure observations + grid/region rollups.
- **Equity overlays** (income/age decile breakdowns): adds `ObservationInput` for socio-demographic attributes per grid_cell; reuses the rollup patterns with a `grouped_by` extension.

These are listed for clarity of architectural extensibility; none ship in v1.

## Cross-references

- [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) — decorator signature, typed input DSL, kernel contract.
- [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) — planner / worker / `grouped_by` resolution / closure walk.
- [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md) — catalog sync.
- [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) — every loader producing the inputs above.
- [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) — `feature_relationship`, transitive containment reads (recompute-on-read), value-column-union invariant.
- [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), Layer A — bundled reference benchmark, default parameters.
