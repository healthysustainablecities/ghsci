# Legacy Indicator Configuration Reference

**For every indicator the legacy GHSCI v0 codebase computes, this document
lists the configuration values that the running code actually reads — traced
line-by-line from the source.**

Legacy codebase audited:
[`healthysustainablecities/global-indicators`](https://github.com/healthysustainablecities/global-indicators).
Local checkout: `/Users/rschifan/Desktop/projects/global-indicators`.

All `file:line` references below are relative to that checkout. Resolved
values use the Las Palmas example region
(`process/configuration/regions/example_ES_Las_Palmas_2023.yml`).

> **What this document is.** A code-traced map of every `ghsci.settings[...]`,
> `r.config[...]`, `ghsci.datasets[...]`, and `ghsci.indicators[...]` access
> that occurs on the path from "user runs the legacy pipeline" to "indicator
> value is written to the database". It is NOT a description of what the YAML
> files declare — those declarations are the inputs; this is the trace of
> what runtime code actually consumes.
>
> **What it explicitly does not do.** Cover reporting-only config (PDF
> templates, language strings, summary text). Those are loaded by
> `analysis_report.py` / `policy_report.py` and have no effect on indicator
> values.

---

## Table of contents

1. [Module-level globals (`ghsci.py`)](#1-module-level-globals-ghscipy)
2. [Region setup (`_region_dictionary_setup`)](#2-region-setup-_region_dictionary_setup)
3. [Building-block algorithms (consumed by every indicator)](#3-building-block-algorithms-consumed-by-every-indicator)
4. [Indicator catalog — per-slug runtime config trace](#4-indicator-catalog--per-slug-runtime-config-trace)
   - 4.1 [Family 1 sample-point access (`sp_access_*`)](#41-family-1--sample-point-access-sp_access_)
   - 4.2 [Family 2 sample-point density (`sp_local_nh_*`)](#42-family-2--sample-point-density-sp_local_nh_)
   - 4.3 [Family 3 sample-point composites](#43-family-3--sample-point-composites)
   - 4.4 [Family 4 grid-cell aggregates](#44-family-4--grid-cell-aggregates)
   - 4.5 [Family 5 city aggregates](#45-family-5--city-aggregates)
5. [Per-indicator parameter index](#5-per-indicator-parameter-index)
6. [Default fallbacks (when region YAML omits a key)](#6-default-fallbacks-when-region-yaml-omits-a-key)
7. [Hard-coded magic numbers (NOT config)](#7-hard-coded-magic-numbers-not-config)
8. [Declared but never read at runtime](#8-declared-but-never-read-at-runtime)
9. [v2 equivalence table](#9-v2-equivalence-table)

---

## 1. Module-level globals (`ghsci.py`)

Loaded once at module import (`ghsci.py:2280-2300`):

```python
settings       = yaml(config.yml)                  # ghsci.py:2288
datasets       = yaml(datasets.yml)                # ghsci.py:2289
osm_open_space = yaml(osm_open_space.yml)          # ghsci.py:2290
indicators     = yaml(indicators.yml)              # ghsci.py:2291
df_osm_dest    = read_csv(osm_destination_definitions.csv)  # ghsci.py:2298
```

Followed by environment-variable shims for PostGIS (`ghsci.py:2304-2314`).

### Live values used on the indicator path

| Access | File:line | Resolved value |
|---|---|---|
| `settings['project']['study_buffer']` | `ghsci.py:209,630` ; `_01_create_study_region.py:160,164,171,190` | **1600** (metres) |
| `settings['project']['units']` | `ghsci.py:631` ; `_01:190` | `'m'` |
| `settings['network_analysis']['pedestrian']` | `ghsci.py:216-218` ; `_03_create_network_resources.py:288` | Boeing & Higgs walking regex (`config.yml:34`) |
| `settings['network_analysis']['neighbourhood_distance']` | `_11_neighbourhood_analysis.py:318` | **1000** (metres) |
| `settings['network_analysis']['accessibility_distance']` | `_11:159, 187, 260, 326` | **500** (metres) |
| `settings['sample_points']['point_sampling_interval']` | `_07_locate_origins_destinations.py:22, 36` | **30** (metres) |

---

## 2. Region setup (`_region_dictionary_setup`)

`ghsci.py:625-700` hoists region-YAML fields and template defaults into
`r.config[...]`. Every downstream script reads `r.config`, not the raw YAML.

### `r.config[...]` (Las Palmas)

| Key | Set at | Resolved value |
|---|---|---|
| `codename` | `ghsci.py:629` | `'example_ES_Las_Palmas_2023'` |
| `crs_srid` | `ghsci.py:635` | `'EPSG:5635'` |
| `crs['srid']` | region YAML `:55` | `5635` |
| `region_dir` | `ghsci.py:636` | `<repo>/process/data/_study_region_outputs/example_ES_Las_Palmas_2023` |
| `study_region_boundary['data']` | region YAML `:74` | `region_boundaries/Example/Las Palmas …EPSG4326.geojson` |
| `study_region_boundary['urban_intersection']` | region YAML `:87` | **`true`** |
| `urban_region['data_dir']` | datasets.yml + region YAML `:280` | GHS UCDB Las Palmas excerpt |
| `urban_query` | region YAML `:288` | `"GHS:UC_NM_MN=='Las Palmas de Gran Canaria' and CTR_MN_NM=='Spain'"` |
| `buffered_urban_study_region` | `ghsci.py:659` = `f'urban_study_region_{study_buffer}{units}'` | `'urban_study_region_1600m'` |
| `population_grid` | `ghsci.py:822` | `'population_100m_2020'` |
| `population['data_type']` | region YAML `:140` | `'raster:Int64'` |
| `population['resolution']` | region YAML `:150` | `'100m'` |
| `population['year_target']` | region YAML `:171` | `2020` |
| `population['raster_band']` | region YAML `:152` | `1` |
| `population['raster_nodata']` | region YAML `:154` | `-200` |
| `population['pop_min_threshold']` | region YAML `:160` | **`1`** (Las Palmas override; `datasets.yml` default for GHS-POP is `5`) |
| `population['crs_srid']` | `ghsci.py:831-833` | `'ESRI:54009'` (Mollweide) |
| `population_grid_field` | `ghsci.py:814` | `'pop_est'` (raster branch) |
| `OpenStreetMap['data_dir']` | region YAML `:181` | `OpenStreetMap/Example/example_las_palmas_2023_osm_20230221.pbf` |
| `osm_prefix` | `ghsci.py:682` | `'osm_20230221'` |
| `network['osmnx_retain_all']` | `ghsci.py:837-838` default | `False` |
| `network['buffered_region']` | `ghsci.py:842` default | `True` |
| `network['polygon_iteration']` | `ghsci.py:844` default | `False` |
| `network['connection_threshold']` | `ghsci.py:846` default | `None` |
| `network['intersection_tolerance']` | region YAML `:221` | **`12`** (metres; template default `10`) |
| `intersections_table` | `ghsci.py:856-858` | `'intersections_osmnx_12m'` |
| `gpkg` | `ghsci.py:688` | `f'{region_dir}/{codename}_1600m_buffer.gpkg'` |
| `point_summary` | `ghsci.py:689` | `'indicators_sample_points'` (hard-coded literal) |
| `grid_summary` | `ghsci.py:690-693` | `'indicators_100m_2020'` |
| `city_summary` | `ghsci.py:694` | `'indicators_region'` (hard-coded literal) |
| `gtfs_feeds` | region YAML `:327-362` | `{guaguas_20230222.zip: {start_date_mmdd: 20230405, end_date_mmdd: 20230605, interpolate_stop_times: false, gtfs_provider: 'Guaguas', ...}}` |

---

## 3. Building-block algorithms (consumed by every indicator)

### 3.1 `_03_create_network_resources.py` — pedestrian network

Reads (in order):
- `r.config['OpenStreetMap']['publication_date']` — `_03:28`
- `r.config['network']['osmnx_retain_all']` — `_03:32, 36, 111, 125` → `False`
- `r.config['network']['buffered_region']` — `_03:48` → `True`
- `r.config['network']['polygon_iteration']` — `_03:107` → `False`
- `r.config['network']['connection_threshold']` — `_03:138-146` → `None`
- `r.config['network']['intersection_tolerance']` — `_03:198, 205` → **12**
- `r.config['crs']['srid']` — `_03:82, 240` → 5635
- `r.config['buffered_urban_study_region']` — `_03:49`
- `ghsci.settings['network_analysis']['pedestrian']` — `_03:288` (the OSMnx `custom_filter`)

**Intersection consolidation** (`_03:203-208`):
```python
intersections = ox.consolidate_intersections(
    G_proj, tolerance=intersection_tolerance, rebuild_graph=False, dead_ends=False,
)
```
> `rebuild_graph=False` ⇒ returns a `GeoSeries` of consolidated **points**.
> Used only for the `intersections_*` PostGIS table (intersection counting).
> Routing in `_11` continues to use the original simplified (un-consolidated) graph.

**Graph simplification**: not an explicit call; osmnx's `graph_from_polygon`
simplifies by default. There is no `osmnx.simplify_graph` invocation in `_03`.

### 3.2 `_04_create_population_grid.py` — population + intersection grid

Reads:
- `r.config['population']['data_type']` — `_04:19` (branches raster vs vector)
- `r.config['population']['data_dir']` — `_04:30`
- `r.config['population']['crs_srid']` — `_04:33` → `'ESRI:54009'`
- `r.config['population_grid']` — `_04:36, 82, 112, 133, 140`
- `r.config['buffered_urban_study_region']` — `_04:63`
- `r.config['intersections_table']` — `_04:77` → `'intersections_osmnx_12m'`
- `r._get_population_denominator()` — `_04:71` → `'pop_est'` (raster fallback at `ghsci.py:1184-1192`)

**Raster ingest**: `raster2pgsql -t 1x1` (`ghsci.py:1494-1500`) imports as
one-pixel-per-row PostGIS raster tiles. **Reprojection** uses
`rasterio.warp.reproject(..., Resampling.nearest, ...)` (`_utils.py:2399`); the
legacy code does NOT use `gdalwarp` for value reprojection.

**Per-cell arithmetic** (`_04:53-82`):
```sql
area_sqkm             = ST_Area(geom) / 1e6
pop_est               = (ST_SummaryStats(rast)).sum    -- DOUBLE, cast to INT on insert (col is `int`, _04:91)
pop_per_sqkm          = pop_est / area_sqkm
intersection_count    = COUNT(*) of intersections intersecting cell
intersections_per_sqkm = intersection_count / area_sqkm
```
> No explicit `round()` call on `pop_est`; an implicit truncation/cast happens
> at insert time because the column type is `int`.

### 3.3 `_05_compile_destinations.py` — OSM destinations

Reads:
- `ghsci.df_osm_dest` — loaded from
  `process/configuration/osm_destination_definitions.csv` (`ghsci.py:2298`).
  Maps OSM tag predicates → `dest_name`.
- `r.config['osm_prefix']` — `_05:142, 156`
- `r.config['custom_destinations']` — `_05:180-182` (Las Palmas: commented out)
- `r.config['crs']['srid']` — `_05:32`

Produces the `destinations` PostGIS layer with a `dest_name` column. The
indicator-side categories `fresh_food_market`, `convenience`, `pt_any`
(`indicators.yml:5-7`) are matched against `dest_name`.

### 3.4 `_06_open_space_areas_setup.py` — public open space

Reads:
- `ghsci.osm_open_space[...]` — loaded from `osm_open_space.yml`.
- `r.config['osm_prefix']`

Produces tables `aos_public_any_nodes_30m_line` and
`aos_public_large_nodes_30m_line`. Two **hard-coded** constants:
- 30 m road-buffer used to project open-space access onto the road network
  (`_06:393, 406`).
- 1.5 ha "large" threshold: `AND a.aos_ha_public > 1.5` (`_06:405`).

### 3.5 `_07_locate_origins_destinations.py` — sample points

Reads:
- `ghsci.settings['sample_points']['points']` — `_07:22` → `'sampling_points'`
- `ghsci.settings['sample_points']['point_sampling_interval']` — `_07:22, 36`
  → **30** (metres along network edges)
- `r.config['crs']['srid']` — `_07:30, 48`
- `r.config['population_grid']` — `_07:50, 69, 94`
- `r.config['population']['pop_min_threshold']` — `_07:71` → **1** for
  Las Palmas. Sample points whose grid cell has `pop_est < 1` are deleted.

### 3.6 `_10_gtfs_analysis.py` + `_gtfs_utils.py` — GTFS headway

Reads:
- `r.config['gtfs_feeds']` — `_10:264-277`
- `r.config['gtfs_feeds'][feed]['start_date_mmdd']` — `_10:280` (`'20230405'`)
- `r.config['gtfs_feeds'][feed]['end_date_mmdd']` — `_10:281` (`'20230605'`)
- `r.config['gtfs_feeds'][feed]['analysis_period']` — `_10:282-285`. If
  absent (Las Palmas omits this), fall back to `ghsci.datasets['gtfs']['analysis_period']`
  (`_10:287`) = **`['07:00:00', '19:00:00']`** (`datasets.yml:257`) — a
  **12-hour weekday window**, not an AM peak.
- `r.config['gtfs_feeds'][feed]['interpolate_stop_times']` — `_10:53-54`
  → `false`
- `r.config['gtfs_feeds'][feed]['modes']` — if absent, fall back to
  `ghsci.datasets['gtfs']['default_modes']` (`_10:229-230`), which identifies
  transit by GTFS route_types (Tram=0, Metro=1, Rail=2, Bus=3, Ferry=4, …).
  Las Palmas omits `modes` → datasets default applies.
- `ghsci.datasets['gtfs']['data_dir']` — `_10:288` → `'transit_feeds'`
- `ghsci.datasets['gtfs']['headway']` — `_10:187` → `'pt_stops_headway'`

**Hard-coded weekday filter** (`_10:262`):
```python
dow = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday']
```

**Headway formula** (`_gtfs_utils.py:522-523`):
```python
t1_min   = 60 * (end_hour - start_hour)        # 60 * (19 - 7) = 720 min
headway  = round(t1_min / departures_count)
```

### 3.7 `setup_sp.py` — sample-point primitives

#### `create_pdna_net(gdf_nodes, gdf_edges, predistance)` — `setup_sp.py:75-112`
- `predistance` is **caller-supplied**. Call site at `_11:159-161` passes
  `ghsci.settings['network_analysis']['accessibility_distance']` = **500 m**.
- Hard-coded: `net.precompute(predistance + 10)` (`setup_sp.py:111`) — pads
  search radius by 10 m for boundary safety.

#### `cal_dist_node_to_nearest_pois(...)` — `setup_sp.py:115-256`
- `distance` is caller-supplied. Call site `_11:184-189` passes
  **500 m** (`accessibility_distance`).
- Hard-coded `k=1` in `network.set_pois(..., 1, ...)` and
  `network.nearest_pois(..., 1, ...)` (`setup_sp.py:172-181, 213-222, 244-251`):
  first-nearest POI only.
- Hard-coded sentinel `-999` for unreached node (`setup_sp.py:181, 222, 251`).
  Re-mapped to `NaN` in `_11:217-218` after rounding to `Int64`.

#### `binary_access_score(df, distance_names, threshold=500)` — `setup_sp.py:428-450`
**This is the production scorer**, invoked at `_11:257-261`:
```python
sample_points[access_score_names] = binary_access_score(
    sample_points, distance_names,
    ghsci.settings['network_analysis']['accessibility_distance'],  # 500
)
```
Formula: `1 if d ≤ 500 else 0`. Null-handling: per-row NaN → score 0 (via
`.fillna(False).astype(int)`, `setup_sp.py:446`); whole-column null → score
NaN (`setup_sp.py:447-449`).

#### `soft_access_score`, `cumulative_gaussian_access_score` — `setup_sp.py:455-520`
**Defined but never called by the production pipeline.** No orchestration
script invokes them. `settings['network_analysis']['soft_threshold_slope'] = 5`
is the formal parameter of `soft_access_score` only, and therefore is **not
consumed on the indicator-computation path** in v0. The v2 opt-in
`scoring="soft_threshold"` parameter that reproduces the logistic formula is
reproducing this unused reference implementation.

#### `create_full_nodes` / `process_distant_nodes` — `setup_sp.py:259-422`
Sample points sitting exactly on a network node get the node's value
directly (`:291-311`). Sample points along an edge get a
**distance-weighted average** of the two terminal node values
(`:399-411`):
```
weight_i = 1 - (node_i_distance / (n1_distance + n2_distance))
```
Aggregation: density values summed with weights; distances aggregated as `min`
(closer node) at `:413-417`.

### 3.8 `_11_neighbourhood_analysis.py` — sample-point indicators

#### `node_level_neighbourhood_analysis(...)` — `_11:48-141`
- `neighbourhood_distance` arg ← `ghsci.settings['network_analysis']['neighbourhood_distance']` (`_11:318`) = **1000 m**.
- All-pairs Dijkstra at `_11:90-103`:
  ```python
  nx.all_pairs_dijkstra_path_length(G_proj, 1000, 'length')
  ```
- Aggregation: for each node, take the **arithmetic mean** of
  `pop_per_sqkm` and `intersections_per_sqkm` over the **unique grid cells**
  reachable within 1000 m (`_11:117`).
- Hard-coded variable mapping (`_11:42-45`):
  ```python
  density_statistics = {
      'pop_per_sqkm':           'sp_local_nh_avg_pop_density',
      'intersections_per_sqkm': 'sp_local_nh_avg_intersection_density',
  }
  ```

#### `calculate_poi_accessibility(...)` — `_11:144-261`
Reads `ghsci.indicators['nearest_node_analyses']` (`_11:165`), and for each
entry calls `cal_dist_node_to_nearest_pois` then `binary_access_score`. Both
are invoked with `accessibility_distance = 500 m`.

#### `calculate_sample_point_indicators(...)` — `_11:263-291`
Reads `ghsci.indicators['sample_point_analyses']` (`_11:271`). For each
entry it dispatches on `formula`:
- `sum` → `df[cols].sum(axis=axis)`
- `max` → `df[cols].max(axis=axis)`
- `sum_of_z_scores` → `((df[cols] - df[cols].mean()) / df[cols].std()).sum(axis=1)`

> The z-score uses the **same study region's** sample-point mean and SD
> (pandas default `ddof=1`), NOT the 25-city literals. The 25-city
> `{mean, sd}` block in `indicators.yml:185-191` is consumed only by reporting
> code (`ghsci.py:1986`, `analysis_report.py`) for the "all-cities reference"
> comparison.

### 3.9 `_12_aggregation.py` — grid and city aggregation

#### `calc_grid_pct_sp_indicators(r, indicators)` — `_12:21-87`
Reads:
- `r.config['population_grid']` — `_12:39`
- `r.config['point_summary']` — `_12:43` → `'indicators_sample_points'`
- `r.config['name']` — `_12:68`
- `r.config['grid_summary']` — `_12:79`
- `indicators['output']['sample_point_variables']` — `_12:46`
- `indicators['output']['neighbourhood_variables']` — `_12:49` (the
  column-rename pairing: `sp_access_*` → `pct_access_500m_*`, `sp_local_nh_*`
  → `local_nh_*`, etc.)
- `indicators['output']['basic_attributes']` — `_12:71`

Aggregation: `gdf_sample_points.groupby('grid_id').mean(numeric_only=False)`
(`_12:59-61`). Then **hard-coded `* 100`** for any column whose name starts
with `pct_access`:
```python
pct_fields = [x for x in gdf_grid if x.startswith('pct_access')]
gdf_grid[pct_fields] = gdf_grid[pct_fields] * 100         # _12:65-66
```

#### `calc_cities_pop_pct_indicators(r, indicators)` — `_12:90-163`
Reads:
- `r.config['grid_summary']` — `_12:112`
- `indicators['output']['neighbourhood_variables']` and
  `indicators['output']['city_variables']` — `_12:124-131` (rename pairs)
- `indicators['output']['extra_unweighted_vars']` — `_12:146`
- `r.config['city_summary']` — `_12:156`

Aggregation: **population-weighted mean** (`_12:134, 141`):
```python
N = gdf_grid['pop_est'].sum()
urban_covariates[city_var] = (gdf_grid['pop_est'] * gdf_grid[nh_var]).sum() / N
```
- The weight column `'pop_est'` is hard-coded — there is no config knob.
- All-null upstream column → `np.nan` (`_12:137-138`).
- Parallel pass: for the four `extra_unweighted_vars`, the **unweighted**
  arithmetic mean of grid-cell values is appended to the same city record
  under the same column name (`_12:144-148`).

---

## 4. Indicator catalog — per-slug runtime config trace

For every slug, the **upstream chain** lists the building blocks (§3.x) that
must run first; **direct accesses** lists the config keys read by the slug's
own computation step.

### 4.1 Family 1 — sample-point access (`sp_access_*`)

All consume:
- Upstream chain: §3.1 → §3.2 → §3.3/§3.4 → §3.5 → §3.6 (for GTFS variants) → §3.7
- §3.8 `calculate_poi_accessibility` then `binary_access_score(threshold=500)`

#### `sp_access_fresh_food_market_score`
- `ghsci.indicators['nearest_node_analyses']['Destinations']`
  (`indicators.yml:3-21`): layers `['destinations']`, `category_field='dest_name'`,
  `categories[0]='fresh_food_market'`, `output_names[0]='fresh_food_market'`.
- `ghsci.settings['network_analysis']['accessibility_distance']` = 500 (read at
  `_11:159, 187, 260`).
- Inherits §3.5 sample-point spacing 30 m; §3.1 network with
  `intersection_tolerance=12`; §3.3 destinations layer from
  `osm_destination_definitions.csv`.

#### `sp_access_convenience_score`
Same as above with `categories[1]='convenience'`,
`output_names[1]='convenience'` (`indicators.yml:6, 20`).

#### `sp_access_pt_osm_any_score`
Same with `categories[2]='pt_any'`, `output_names[2]='pt_osm_any'`
(`indicators.yml:7, 21`). The `pt_any` POIs come from the **OSM-derived**
destinations layer; the slug is explicitly distinct from the GTFS variants
(per the comment block `indicators.yml:14-17`).

#### `sp_access_pt_gtfs_any_score`, `sp_access_pt_gtfs_freq_30_score`, `sp_access_pt_gtfs_freq_20_score`
- `ghsci.indicators['nearest_node_analyses']['Public transport (GTFS)']`
  (`indicators.yml:35-50`):
  - `layers = ['pt_stops_headway']` (from §3.6)
  - `filter_field = 'headway'`
  - `filter_iterations = ['>=0', '<=30', '<=20']`
  - `output_names = ['pt_gtfs_any', 'pt_gtfs_freq_30', 'pt_gtfs_freq_20']`
- The 20-/30-minute headway thresholds live in `indicators.yml`, not
  `config.yml` or `datasets.yml`.
- Inherits §3.6 GTFS config (analysis_period 07:00–19:00 from datasets.yml
  fallback, weekday-only `dow`, headway formula `t1_min / departures_count`).
- If `r.config['gtfs_feeds']` is empty, `_11:199-207` produces an all-NaN
  DataFrame for these three slugs.

#### `sp_access_pt_any_score`
- `ghsci.indicators['sample_point_analyses']['Best PT (any) access score']`
  (`indicators.yml:52-58`):
  - `columns = [sp_access_pt_osm_any_score, sp_access_pt_gtfs_any_score]`
  - `formula = max`, `axis = 1`
- Computed at `_11:285-286`: `df[cols].max(axis=1)`. No config read beyond the
  two inputs.

#### `sp_access_public_open_space_any_score`, `sp_access_public_open_space_large_score`
- `ghsci.indicators['nearest_node_analyses']['Public open space']`
  (`indicators.yml:22-34`):
  - `layers = ['aos_public_any_nodes_30m_line', 'aos_public_large_nodes_30m_line']`
  - `output_names = ['public_open_space_any', 'public_open_space_large']`
- The two layers and the **1.5 ha "large" threshold** + **30 m road-buffer**
  are hard-coded in §3.4 (`_06_open_space_areas_setup.py:393, 405, 406`) — NOT
  config-driven.
- Then §3.7 `binary_access_score(threshold=500)`.

### 4.2 Family 2 — sample-point density (`sp_local_nh_*`)

Both produced by §3.8 `node_level_neighbourhood_analysis` then §3.7
`create_full_nodes` (distance-weighted projection to sample points).

#### `sp_local_nh_avg_pop_density`
- `ghsci.settings['network_analysis']['neighbourhood_distance']` = **1000 m**
  (`_11:318`).
- Reads grid column `pop_per_sqkm` from §3.2.
- Hard-coded mapping `_11:42-45`.
- Inherits `pop_min_threshold=1` from §3.5 (sample points landing on `pop<1`
  cells were deleted upstream).

#### `sp_local_nh_avg_intersection_density`
- Same algorithm. Reads `intersections_per_sqkm` from §3.2, which is itself
  derived from the consolidated-intersection points produced by §3.1 with
  `intersection_tolerance=12 m`.

### 4.3 Family 3 — sample-point composites

#### `sp_daily_living_score`
- `ghsci.indicators['sample_point_analyses']['Daily living score']`
  (`indicators.yml:60-66`):
  - `columns = [sp_access_fresh_food_market_score, sp_access_convenience_score, sp_access_pt_any_score]`
  - `formula = sum`, `axis = 1`
- Computed at `_11:283-284`: `df[cols].sum(axis=1)`. Range 0–3 (integer
  counts of binary thresholds passed).

#### `sp_walkability_index`
- `ghsci.indicators['sample_point_analyses']['Walkability index']`
  (`indicators.yml:67-74`):
  - `columns = [sp_daily_living_score, sp_local_nh_avg_pop_density, sp_local_nh_avg_intersection_density]`
  - `formula = sum_of_z_scores`, `axis = 0`
- Computed at `_11:287-291`:
  ```python
  ((sample_points[cols] - sample_points[cols].mean()) / sample_points[cols].std()).sum(axis=1)
  ```
- z-score uses **within-region** mean/SD; the 25-city literals in
  `indicators.yml:185-191` are NOT read here.

### 4.4 Family 4 — grid-cell aggregates

All produced by §3.9 `calc_grid_pct_sp_indicators`. No new config reads beyond
the rename pairs and the hard-coded `*100` for `pct_access_*` columns.

| Slug | Sample-point source (rename pair) | `*100` applied? |
|---|---|---|
| `pct_access_500m_fresh_food_market_score` | `sp_access_fresh_food_market_score` | yes |
| `pct_access_500m_convenience_score` | `sp_access_convenience_score` | yes |
| `pct_access_500m_pt_osm_any_score` | `sp_access_pt_osm_any_score` | yes |
| `pct_access_500m_public_open_space_any_score` | `sp_access_public_open_space_any_score` | yes |
| `pct_access_500m_public_open_space_large_score` | `sp_access_public_open_space_large_score` | yes |
| `pct_access_500m_pt_gtfs_any_score` | `sp_access_pt_gtfs_any_score` | yes |
| `pct_access_500m_pt_gtfs_freq_30_score` | `sp_access_pt_gtfs_freq_30_score` | yes |
| `pct_access_500m_pt_gtfs_freq_20_score` | `sp_access_pt_gtfs_freq_20_score` | yes |
| `pct_access_500m_pt_any_score` | `sp_access_pt_any_score` | yes |
| `local_nh_population_density` | `sp_local_nh_avg_pop_density` | no |
| `local_nh_intersection_density` | `sp_local_nh_avg_intersection_density` | no |
| `local_daily_living` | `sp_daily_living_score` | no |
| `local_walkability` | `sp_walkability_index` | no |

> The `500m` in `pct_access_500m_*` slug names is a **name token only** — there
> is no 500 m numeric read at the aggregation step. The 500 m threshold was
> already baked into the upstream `binary_access_score`.

### 4.5 Family 5 — city aggregates

All produced by §3.9 `calc_cities_pop_pct_indicators`. Pop-weighted mean
(`pop_est × indicator`).sum() / `pop_est`.sum(), with `pop_est` hard-coded as
the weight column.

| Slug | Grid-cell source (rename pair) |
|---|---|
| `pop_pct_access_500m_fresh_food_market_score` | `pct_access_500m_fresh_food_market_score` |
| `pop_pct_access_500m_convenience_score` | `pct_access_500m_convenience_score` |
| `pop_pct_access_500m_pt_osm_any_score` | `pct_access_500m_pt_osm_any_score` |
| `pop_pct_access_500m_public_open_space_any_score` | `pct_access_500m_public_open_space_any_score` |
| `pop_pct_access_500m_public_open_space_large_score` | `pct_access_500m_public_open_space_large_score` |
| `pop_pct_access_500m_pt_gtfs_any_score` | `pct_access_500m_pt_gtfs_any_score` |
| `pop_pct_access_500m_pt_gtfs_freq_30_score` | `pct_access_500m_pt_gtfs_freq_30_score` |
| `pop_pct_access_500m_pt_gtfs_freq_20_score` | `pct_access_500m_pt_gtfs_freq_20_score` |
| `pop_pct_access_500m_pt_any_score` | `pct_access_500m_pt_any_score` |
| `pop_nh_pop_density` | `local_nh_population_density` |
| `pop_nh_intersection_density` | `local_nh_intersection_density` |
| `pop_daily_living` | `local_daily_living` |
| `pop_walkability` | `local_walkability` |

Plus, per `indicators.yml:127-131` and `_12:144-148`, an **unweighted** mean
of `[local_nh_population_density, local_nh_intersection_density,
local_daily_living, local_walkability]` is appended to the same city record
under the same column name. The unweighted variant does NOT get a separate
slug name.

---

## 5. Per-indicator parameter index

Columns:
- **POI search radius** — pandana `nearest_pois(distance=…)` cap; ALWAYS 500 m (= `accessibility_distance`)
- **Binary threshold** — `binary_access_score(threshold=…)`; ALWAYS 500 m
- **Network-extraction buffer** — `study_buffer`; only applied at OSM-fetch / network-build time
- **Density buffer** — `neighbourhood_distance`; Dijkstra cutoff for Family 2

| Slug | POI search | Binary threshold | Net-extract buffer | Density buffer | Spacing | Int. tolerance | Pop threshold | Aggregation |
|---|---|---|---|---|---|---|---|---|
| `sp_access_fresh_food_market_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point |
| `sp_access_convenience_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point |
| `sp_access_pt_osm_any_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point |
| `sp_access_pt_gtfs_any_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point (GTFS) |
| `sp_access_pt_gtfs_freq_30_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point (GTFS ≤30) |
| `sp_access_pt_gtfs_freq_20_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point (GTFS ≤20) |
| `sp_access_pt_any_score` | — | — | 1600 m | — | 30 m | 12 m | n/a | row-wise `max(osm, gtfs)` |
| `sp_access_public_open_space_any_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point |
| `sp_access_public_open_space_large_score` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | n/a | per sample point (≥ 1.5 ha) |
| `sp_local_nh_avg_pop_density` | n/a | n/a | 1600 m | **1000 m** | 30 m | 12 m | pop ≥ 1 (upstream filter) | mean over reached unique cells |
| `sp_local_nh_avg_intersection_density` | n/a | n/a | 1600 m | **1000 m** | 30 m | 12 m | n/a | mean over reached unique cells |
| `sp_daily_living_score` | — | — | 1600 m | — | 30 m | 12 m | n/a | row-wise `sum(fresh_food, convenience, pt_any)` |
| `sp_walkability_index` | — | — | 1600 m | — | 30 m | 12 m | — | column-wise z-score sum (within-region mean/SD) |
| `pct_access_500m_*` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | pop ≥ 1 | `100 × mean()` per grid cell |
| `local_nh_population_density` | n/a | n/a | 1600 m | 1000 m | 30 m | 12 m | pop ≥ 1 | `mean()` per grid cell |
| `local_nh_intersection_density` | n/a | n/a | 1600 m | 1000 m | 30 m | 12 m | pop ≥ 1 | `mean()` per grid cell |
| `local_daily_living` | — | 500 m | 1600 m | — | 30 m | 12 m | pop ≥ 1 | `mean()` per grid cell |
| `local_walkability` | — | — | 1600 m | — | 30 m | 12 m | — | `mean()` per grid cell |
| `pop_pct_access_500m_*` | 500 m | 500 m | 1600 m | — | 30 m | 12 m | pop ≥ 1 | pop-weighted mean over urban region |
| `pop_nh_pop_density` | n/a | n/a | 1600 m | 1000 m | 30 m | 12 m | pop ≥ 1 | pop-weighted mean |
| `pop_nh_intersection_density` | n/a | n/a | 1600 m | 1000 m | 30 m | 12 m | pop ≥ 1 | pop-weighted mean |
| `pop_daily_living` | — | 500 m | 1600 m | — | 30 m | 12 m | pop ≥ 1 | pop-weighted mean |
| `pop_walkability` | — | — | 1600 m | — | 30 m | 12 m | — | pop-weighted mean |

---

## 6. Default fallbacks (when region YAML omits a key)

| Region YAML key absent | Fallback applied at | Default value |
|---|---|---|
| `network.osmnx_retain_all` | `ghsci.py:838` | `False` |
| `network.buffered_region` | `ghsci.py:842` | `True` |
| `network.polygon_iteration` | `ghsci.py:844` | `False` |
| `network.connection_threshold` | `ghsci.py:846` | `None` |
| `study_region_boundary.urban_intersection` | `ghsci.py:917-920` | `False` |
| `population.population_denominator` (vector branch) | `ghsci.py:823-826` | `population_grid_field` (`pop_est`) |
| `custom_aggregations` | `ghsci.py:695-696` | `{}` |
| `gtfs_feeds[feed].analysis_period` | `_10:287` → `datasets.yml:257` | `['07:00:00', '19:00:00']` |
| `gtfs_feeds[feed].modes` | `_10:229-230` → `datasets.yml:246-255` | GTFS route_types 0/1/2/3/4 (Tram/Metro/Rail/Bus/Ferry) |

---

## 7. Hard-coded magic numbers (NOT config)

| Constant | File:line | Role |
|---|---|---|
| `binary_access_score`, not `soft_access_score` | `_11:257-261` | Production scorer choice (no config knob) |
| `× 100` for `pct_access*` columns | `_12:65-66` | Proportion → percent |
| `−999` sentinel for unreached node | `setup_sp.py:181, 222, 251` | Remapped to NaN at `_11:218` |
| `+10 m` precompute padding | `setup_sp.py:111` | `net.precompute(predistance + 10)` |
| `k=1` first-nearest-only | `setup_sp.py:172-181, 213-222, 244-251` | `network.set_pois(..., 1, ...)` and `nearest_pois(..., 1, ...)` |
| `pop_est` as the city-level weight column | `_12:134, 141` | No knob to weight by anything else |
| `density_statistics` mapping (`pop_per_sqkm → sp_local_nh_avg_pop_density`, …) | `_11:42-45` | Not config-driven |
| 30 m road-buffer for `aos_public_*_nodes_30m_line` | `_06:393, 406` | Not config-driven |
| 1.5 ha "large" public-open-space threshold | `_06:405` | Not config-driven |
| `dow = ['monday', ..., 'friday']` (weekdays-only GTFS) | `_10:262` | Not config-driven |
| `area_sqkm = ST_Area(geom) / 1e6`; `pop_per_sqkm = pop_est / area_sqkm`; `intersections_per_sqkm = intersection_count / area_sqkm` | `_04:53-82` | Per-grid arithmetic |
| `t1_min = 60 × (end_hour − start_hour)`; `headway = round(t1_min / departures_count)` | `_gtfs_utils.py:522-523` | Analysis-period width drives headway |
| Headway threshold filters `'>=0','<=30','<=20'` | `indicators.yml:39-42` | Declared but treated as load-bearing constants |
| z-score uses `df[cols].std()` (pandas `ddof=1`) | `_11:289-291` | Within-region SD, not 25-city SD |
| 25-city reference literals (`local_nh_population_density mean=11093.1 sd=13637.9`, etc.) | `indicators.yml:185-191` | **Reporting-only**; NOT consumed by indicator computation |
| `'point_id'` as the sample-point id column | `_11:240` (and `_07` SQL) | Hard-coded; `settings.sample_points.points_id` is declared but never read |
| `'pop_est'` as the integer population column | `_04:91` (column type `int`) | Implicit truncation on insert; no explicit `round()` |

---

## 8. Declared but never read at runtime

Configuration values that appear in `config.yml` / `datasets.yml` / region YAML
but are not consumed by any code on the indicator-computation path:

| Key | Declared at | Notes |
|---|---|---|
| `settings.network_analysis.soft_threshold_slope` | `config.yml:40` (value `5`) | Parameter of `setup_sp.soft_access_score`, which is never called by the indicator pipeline (only `binary_access_score` is invoked at `_11:257-261`). |
| `settings.sample_points.points_id` | `config.yml:27` (`'location_id'`) | Sample-point id column is hard-coded as `'point_id'` in `_07` and `_11:240`. |
| `settings.project.chunk_size` | `config.yml:9` (`100`) | Referenced by an older chunked neighbourhood-analysis path; not used by current `_11`. |
| `settings.project.multiprocessing` | `config.yml:13` (`6`) | Not read on the indicator path. |
| `datasets.gtfs.headway_intervals` | `datasets.yml:258` | datasets.yml explicitly notes "currently these are hard coded though; so this variable is not used". The 20/30 cutoffs come from `indicators.yml:filter_iterations`. |

---

## 9. v2 equivalence table

For every legacy config key actually read at runtime above, the v2 equivalent
location.

| Legacy key (live) | v2 equivalent |
|---|---|
| `settings.project.study_buffer = 1600` | `ProjectConfig.region.buffer_m = 1600.0` |
| `settings.project.units = 'm'` | implicit (v2 stores EPSG:4326, projects per-op) |
| `settings.network_analysis.pedestrian` | `NetworkLoaderParams.overpass_walk_filter` (when `pbf_reader="overpass"`) |
| `settings.network_analysis.neighbourhood_distance = 1000` | `indicators.overrides["sp_local_nh_avg_pop_density"].density_buffer_m = 1000.0` (and the same for `sp_local_nh_avg_intersection_density`) |
| `settings.network_analysis.accessibility_distance = 500` (legacy: both pandana search radius AND binary threshold) | `indicators.overrides["sp_distance_<destination>_m"].accessibility_distance_m = 500.0` (search radius, per distance producer). Binary 500 m threshold lives inside each Family-1 indicator kernel as `threshold_m=500.0`. |
| `settings.sample_points.point_sampling_interval = 30` | `sample_points.interval_m = 30.0` |
| `crs.srid = 5635` | `ProjectConfig.metric_crs.id = "EPSG:5635"` |
| `study_region_boundary.urban_intersection = true` | `region.kind="file"` pointed at the GHS-UCDB urban-centre polygon with a `where` filter (the urban polygon IS the region) |
| `population.pop_min_threshold = 1` | `RasterGridLoaderParams.min_value_threshold = 1.0` |
| `population.raster_band = 1` | `RasterGridLoaderParams.band = 1` |
| `population.raster_nodata = -200` | `RasterGridLoaderParams.nodata = -200.0` |
| `network.intersection_tolerance = 12` (for `intersections_*` PostGIS table; routing graph stays un-consolidated because `rebuild_graph=False`) | `NetworkLoaderParams.intersection_tolerance_m = 12.0` + `indicators.overrides["sp_local_nh_avg_intersection_density"].intersection_count_tolerance_m = 12.0` (also set it on `sp_local_nh_avg_pop_density`; set both to the same value for parity) |
| `network.osmnx_retain_all = false` | `NetworkLoaderParams.retain_all = False` |
| `network.buffered_region = true` | implied by `ProjectConfig.region.buffer_m = 1600.0` |
| `network.connection_threshold = None` | `NetworkLoaderParams.connection_threshold = None` |
| `gtfs_feeds[feed].interpolate_stop_times = false` | `GtfsLoaderParams.interpolate_stop_times = False` |
| `gtfs_feeds[feed].start_date_mmdd / end_date_mmdd` | `GtfsLoaderParams.representative_date` (v2 picks one date; legacy uses a date range — pick a representative weekday) |
| `datasets.gtfs.analysis_period = ['07:00:00', '19:00:00']` | Not currently a first-class v2 knob; the v2 GTFS path uses TCQSM time windows (`GtfsLoaderParams.time_window`). For exact legacy parity, set the time window to span weekday 07:00–19:00. |
| `datasets.gtfs.default_modes` | `GtfsLoaderParams.route_types` (`None` keeps all standard GTFS route_types) |
| `indicators.output.sample_point_variables` / `neighbourhood_variables` rename pairing | v2 Family-4 indicator kernels read sp_* observations and emit `local_*` / `pct_access_500m_*` results; mapping lives in `indicators/builtins/grid_aggregations.py` |
| `indicators.output.neighbourhood_variables` / `city_variables` rename pairing | v2 Family-5 indicator kernels; mapping in `indicators/builtins/city_aggregations.py` |
| `indicators.sample_point_analyses.*.formula` (`max`, `sum`, `sum_of_z_scores`) | v2 Family-3 kernels in `indicators/builtins/composites.py` and `composites_legacy.py` |
| Aggregation method choice (legacy: `mean()` per groupby) | `indicators.overrides["sp_local_nh_avg_pop_density"].density_formula = "unique_cell_mean"` for Family-2 density (and the same for `sp_local_nh_avg_intersection_density`; v2 default `"network_buffer_sum"` differs) |
| Sample-point clipping (legacy: implicit via `pop_est<1` delete + buffered_urban_study_region) | `sample_points.clip_to_grid_cells = True` |
| `setup_sp.binary_access_score(threshold=500)` | Hard-coded `threshold_m=500.0` inside each Family-1 indicator kernel |

### Keys with **no v2 counterpart** because legacy doesn't consume them at runtime

- `settings.network_analysis.soft_threshold_slope = 5` — never read by the
  legacy indicator pipeline. The logistic formula `1/(1+exp(k·((d-500)/500)))`
  is reproduced only by the v2 opt-in `scoring="soft_threshold"` parameter,
  which intentionally mirrors `setup_sp.soft_access_score` despite it being
  unused upstream.
- `settings.sample_points.points_id`, `settings.project.chunk_size`,
  `settings.project.multiprocessing`, `datasets.gtfs.headway_intervals` — see §8.

---

**Last updated:** 2026-05-14.
**Maintained by:** keep in sync with the legacy reference checkout at
`/Users/rschifan/Desktop/projects/global-indicators`. Every code citation
above is a `file:line` reference verifiable in that checkout. When porting
a new indicator from legacy to v2, update this document and
[`LEGACY_PARITY_CONFIGURATION.md`](LEGACY_PARITY_CONFIGURATION.md).
