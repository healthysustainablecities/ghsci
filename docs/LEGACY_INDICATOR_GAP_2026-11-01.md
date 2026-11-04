# Legacy → GHSCI indicator gap review (2026-11-01)

**Question.** Which indicators does the legacy app
([healthysustainablecities/global-indicators](https://github.com/healthysustainablecities/global-indicators))
produce that GHSCI does not? The goal is a list of indicators to add so that GHSCI
replicates what the legacy app does.

**Scope.** This review covers *what* each indicator is: its name, grain and meaning.
It does not cover how anything is computed.

**Status (2026-11-02).** G1 and G2 are implemented on branch
`feat/legacy-core-destination-walkability`:
- G1: `z_local_nh_population_density`, `z_local_nh_intersection_density`,
  `z_local_daily_living`, `all_cities_walkability_below_median` and
  `pop_pct_all_cities_walkability_below_median`.
- G2: `grid_dest_count_<key>`, `dest_count_<key>`, `dest_per_sqkm_<key>` and
  `dest_per_sqkm_per_10kpop_<key>` for each of the 9 POI categories. The taxonomy's
  `pt_any` is keyed `pt_osm_any`, which settles the `pt_any` clash in §5.

That makes 111 indicators. The 25-city p25/p50/p75 comparison stays report content.

**Status (2026-11-04).** G6 is implemented as the `custom_area` grain (ADR 0020): one uploaded file per project, 39 `area_*` indicators, a Settings page, an Analysis panel and a map. Legacy's options are left out for now: several files, `clip: false`, `aggregate_within_distance`, `weight`, `area_weighted: false`, `join`, `keep_columns`, `OSM:` polygons and area-from-area.

## TL;DR

- **The core legacy indicator set is fully covered.** That is the walking accessibility,
  walkability, population and street-network set that legacy computes by default
  (`indicators.yml`). Every legacy core variable maps to one of GHSCI's **70** registered
  indicators (§2).
- **Everything else in legacy is missing from GHSCI.** That is 16 families, in two tiers:
  - **Tier 1, in the released legacy (4.16.2, `main`).** These are things legacy users
    have today:
    - destination counts and densities;
    - Earth Engine green space (LPUGS);
    - Earth Engine urban heat vulnerability (GUHVI, 16 variables);
    - policy-review indicators (presence and quality scores over 32 measures);
    - the custom-areas aggregation grain;
    - two small report-derived values.
  - **Tier 2, only on the unreleased legacy development branch (`cycling-2025`, 4.17.0).**
    These are:
    - configurable multi-distance walking accessibility (`sp_walk_*`, with average
      distances, pooled food, all-categories composites, activity centres,
      diversity/richness);
    - straight-line catchments;
    - the full cycling (Level of Traffic Stress) accessibility suite;
    - walkability variants, including heat-adjusted ones;
    - composite indices (Mazziotta–Pareto);
    - linkage to external indicators;
    - longitudinal change and equity metrics.
- **Most of the gap is opt-in in legacy.** It is switched off by default and is not
  configured by the Las Palmas example. In legacy, the only default-on outputs missing
  from GHSCI are:
  - destination summaries;
  - the walkability-below-median share and the 25-city z-score components.
  - Policy pages are also on by default, but they only score anything when a completed
    checklist is supplied.

The prioritised add-list is §5.

---

## 1. Sources and method

### Legacy branches

All three branches were fetched on 2026-11-01. Each is a strict subset of the next:
`main` ⊂ `cycling-2025` and `dev` ⊂ `cycling-2025`.

| Branch | Release | Last commit | Role |
|---|---|---|---|
| `origin/main` | **4.16.2** (`GHSCI_RELEASE`) | 2026-09-01 | Released product. GHSCI's `methodology: legacy_v4_16` targets this. |
| `origin/dev` | 4.15.0 | 2026-08-13 | Behind `main`. Nothing extra. |
| `origin/cycling-2025` | **4.17.0** (unreleased) | 2026-10-08 | Superset: 128 commits past `main`, including cycling, configurable walking, euclidean, composite, linkage, walkability variants, longitudinal and dashboard. |

The modules that exist only on `cycling-2025`, and not on `main`, are:

- `_accessibility_spec.py`, `_pedestrian_accessibility.py`, `_euclidean_accessibility.py`
- `_cycling_lts_network.py`, `_cycling_accessibility.py`
- `_walkability_variants.py`, `_linkage_indicators.py`, `_composite_index.py`
- `longitudinal.py`, `_export_dashboard.py`

`main` already has `_earth_engine_indicators.py` and `policy_report.py`.

One oddity: `main`'s data dictionary already *documents* the `sp_walk_*` and activity-centre
names, but no module on `main` produces them. They are implemented only on `cycling-2025`.

### Legacy inputs read

All paths below are under `process/` on `origin/cycling-2025`.

- **Indicator definitions:**
  - `configuration/templates/indicators.yml` (core; identical on `main`);
  - `configuration/templates/indicators-ee.yml`;
  - `configuration/assets/output_data_dictionary.csv`.
- **Region config:** `configuration/templates/region_template.yml`, `config.yml`, and
  `configuration/regions/region-json-schema.json`.
- **Producing modules:** `subprocesses/_05`, `_08`–`_12`, and every module listed above.
- **Policy and reports:** `policy_report.py`, `policies.yml`,
  `data/policy_review/gohsc-policy-indicator-checklist.xlsx`,
  `configuration/templates/_report_configuration.xlsx`, and `subprocesses/ghsci.py`
  (report-derived statistics).

### GHSCI side

`indicator_registry.all_specs()` at `d49cb562` returns 70 slugs:

| Grain | Slugs |
|---|---|
| sample_point | 21 |
| grid_cell | 23 |
| region | 26 |

There is no cycling, Earth Engine, euclidean, policy, composite-index, longitudinal or
custom-area code in `src/ghsci/`. The only policy hits are the ported i18n report strings.

### Conventions

- **Legacy grain names.**
  - *sample point*: prefix `sp_`.
  - *grid*: legacy calls this "neighbourhood". The grid-grain prefix is `pct_`, or none.
  - *city*: prefix `pop_` (population-weighted). Some variables are also written unweighted
    under the bare name.
  - *custom areas*: user-supplied polygons. GHSCI's equivalents are `sample_point`,
    `grid_cell`, `region` and nothing, respectively.
- **Placeholders.** `[d]` is a destination, `[x]` a distance band in metres, and `[m]` a
  cycling network measure.

---

## 2. Already covered: legacy core ↔ GHSCI mapping

These are all produced by default in legacy, from `indicators.yml` plus the report-time
statistics in `ghsci.py`.

### 2.1 Sample point (legacy 21, GHSCI 21)

| Legacy variable | GHSCI slug |
|---|---|
| `sp_nearest_node_fresh_food_market` | `sp_distance_fresh_food_market_m` |
| `sp_nearest_node_convenience` | `sp_distance_convenience_m` |
| `sp_nearest_node_pt_osm_any` | `sp_distance_pt_osm_any_m` |
| `sp_nearest_node_public_open_space_any` | `sp_distance_public_open_space_any_m` |
| `sp_nearest_node_public_open_space_large` | `sp_distance_public_open_space_large_m` |
| `sp_nearest_node_pt_gtfs_any` | `sp_distance_pt_gtfs_any_m` |
| `sp_nearest_node_pt_gtfs_freq_30` | `sp_distance_pt_gtfs_freq_30_m` |
| `sp_nearest_node_pt_gtfs_freq_20` | `sp_distance_pt_gtfs_freq_20_m` |
| `sp_access_{fresh_food_market, convenience, pt_osm_any, public_open_space_any, public_open_space_large, pt_gtfs_any, pt_gtfs_freq_30, pt_gtfs_freq_20, pt_any}_score` (9) | same names (9) |
| `sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density` | same |
| `sp_daily_living_score`, `sp_walkability_index` | same |

Legacy has no `sp_nearest_node_pt_any`. `pt_any` is only the larger of two scores, which
GHSCI matches.

### 2.2 Grid (legacy 19 stored + report-time; GHSCI 23)

| Legacy variable | GHSCI slug |
|---|---|
| `area_sqkm`, `pop_est`, `pop_per_sqkm` | `grid_area_sqkm`, `grid_population`, `population_per_sqkm` |
| `intersection_count`, `intersections_per_sqkm`, `urban_sample_point_count` | `grid_intersection_count`, `grid_intersections_per_sqkm`, `grid_sample_point_count` |
| `pct_access_500m_[d]_score` (9 destinations) | same names (9) |
| `local_nh_population_density`, `local_nh_intersection_density`, `local_daily_living`, `local_walkability` | same |
| `all_cities_walkability` (report-time) | `all_cities_walkability` |
| (report-time, city only in legacy) | GHSCI extras, stored per cell: `all_cities_walkability_above_median`, `local_nh_population_density_meets_threshold`, `local_nh_intersection_density_meets_threshold` |

### 2.3 City / region (legacy 23 stored + report-time; GHSCI 26)

| Legacy variable | GHSCI slug |
|---|---|
| `Area (sqkm)`, `Population estimate`, `Population per sqkm` | `region_area_sqkm`, `region_population`, `pop_per_sqkm` |
| `Intersections`, `Intersections per sqkm`, `urban_sample_point_count` | `intersection_count`, `intersections_per_sqkm`, `urban_sample_point_count` |
| `pop_pct_access_500m_[d]_score` (9) | same names (9) |
| `pop_nh_pop_density`, `pop_nh_intersection_density`, `pop_daily_living`, `pop_walkability` | same |
| unweighted city `local_nh_population_density`, `local_nh_intersection_density`, `local_daily_living`, `local_walkability` | `mean_nh_pop_density`, `mean_nh_intersection_density`, `mean_daily_living`, `mean_walkability` |
| `walkability_above_median_pct` (report-time) | `pop_pct_all_cities_walkability_above_median` |
| population-density threshold % (≥ 5700/km², report-time) | `pop_pct_nh_population_density_meets_threshold` |
| intersection-density threshold % (≥ 100/km², report-time) | `pop_pct_nh_intersection_density_meets_threshold` |

`Continent`, `Country`, `ISO 3166-1 alpha-2` and `study_region` are metadata columns on
the legacy region row, not indicators.

---

## 3. Tier 1 gaps: present in released legacy (4.16.2)

### G1. Small gaps in the core report set (default ON in legacy)

| Missing indicator | Grain | Meaning | Legacy source |
|---|---|---|---|
| `walkability_below_median_pct` | city | % of population in cells *below* the 25-city median walkability (the complement of the above-median share) | `subprocesses/ghsci.py:~4010-4030` |
| `z_local_nh_population_density`, `z_local_nh_intersection_density`, `z_local_daily_living` | grid | The three z-score components of `all_cities_walkability`, against the 25-city mean and SD | `ghsci.py:3582-3700` |
| 25-city reference comparison (p25/p50/p75) for 6 access indicators | city | The city's `pop_pct_access_500m_*` placed against the 25-city distribution. This is report content, not a new variable; the reference values are in `indicators.yml` → `report.accessibility` | `ghsci.py:3937-3988` |

### G2. Destination summaries (default ON in legacy, as tables)

Legacy imports 9 OSM destination categories:

- `fresh_food_market`
- `convenience`
- `pt_any`
- `restaurant`
- `cafe`
- `food_court`
- `fast_food`
- `pub`
- `bar`

Only the first three feed access indicators; the other six are counted only. GHSCI's
`who_destinations.yaml` already ingests the same 9 categories but produces no count
indicator.

| Missing indicator | Grain | Meaning | Legacy source |
|---|---|---|---|
| destination count by category | region (buffered extent) | Count of each `dest_name` (`dest_type.count`) | `_05_compile_destinations.py:140-148, 315-322` |
| destination count by category | grid | Count of each destination category in the cell (`population_dest_summary`) | `_08_destination_summary.py:20-30` |
| destination count by category | region | Count within the urban region (`urban_dest_summary.count`) | `_08:35-53` |
| `dest_per_sqkm` by category | region | Destinations per km² | `_08:44` |
| `dest_per_sqkm_per_10kpop` by category | region | Destinations per km² per 10 000 residents | `_08:45` |

At GHSCI's current 9 categories this is **9 × ~4 = ~36 indicators**.

The GTFS per-mode summary (stops, and % with headway ≤ 30 or ≤ 20) is **printed only, never
stored** in legacy (`_10_gtfs_analysis.py:163-200`). It is listed here for completeness and
is not required for parity.

### G3. Earth Engine: Large Public Urban Green Space (OPT-IN: `gee: true`)

LPUGS is public open space of at least 1 ha with mean NDVI of at least 0.2. NDVI comes from
Sentinel-2.

| Missing indicator | Grain | Meaning |
|---|---|---|
| `sp_nearest_node_large_public_green_space` | sample point | Network distance (m) to the nearest LPUGS |
| `sp_access_large_public_green_space_score` | sample point | 1/0: LPUGS within 500 m |
| `pct_access_500m_large_public_green_space_score` | grid | % of sample points in the cell with access |
| `pop_pct_access_500m_large_public_green_space_score` | city | Population-weighted % with access |
| Overall greenery % | city (report) | % of valid NDVI pixels in the region with NDVI ≥ 0.2 |
| `large_public_urban_green_space` | layer | LPUGS polygons (ha, mean NDVI), used as a map overlay |

Source: `configuration/templates/indicators-ee.yml:35-45, 183, 214, 245`;
`subprocesses/_earth_engine_indicators.py:334-614`; `_utils.py:1371-1379`.

This family needs a new data source. GHSCI has no satellite or NDVI input today.

### G4. Earth Engine: Global Urban Heat Vulnerability Index (OPT-IN: `gee: true`)

There are 16 variables. Each is written at sample point (`sp_urban_heat_*`), grid
(`urban_heat_*`) and city, both population-weighted (`pop_urban_heat_*`) and unweighted
(`urban_heat_*`). That makes **17 sample-point + 17 grid + 33 city columns** with LPUGS
included.

| Variable suffix (`urban_heat_…`) | Meaning | External dataset |
|---|---|---|
| `land_surface_temp_c` | Land surface temperature (°C), hottest third of the year | Landsat 8 L2; MODIS MOD11A1 for period selection |
| `exposure_index` | **Heat Exposure Index (HEI)**, 0–100 | derived |
| `land_surface_albedo` | Surface albedo (inverted) | Landsat 8 TOA |
| `ndvi` | Vegetation index (inverted) | Sentinel-2 SR |
| `ndbi` | Built-up index | Sentinel-2 SR |
| `local_climate_zone_ordered` | Local Climate Zone class, ordered by heat retention | RUB global LCZ map |
| `population_density_per_sqkm` | Population density | GHS-POP 2025, 1 km |
| `vulnerable_pop_pct` | % of population aged 0–4 or 65+ | WorldPop age/sex |
| `sensitivity_index` | **Heat Sensitivity Index (HSI)**, 0–100 | derived |
| `child_dependency_ratio` | Population aged 0–14 ÷ population aged 15–64 | WorldPop age/sex |
| `subnational_hdi` | Subnational Human Development Index | Earth Engine asset `GUHVI/SHDI` (probably Global Data Lab) |
| `infant_mortality_rate` | Infant deaths per 1000 live births | Earth Engine asset `GUHVI/IMR` (provenance unconfirmed) |
| `adaptive_capability_index` | **Adaptive Capability Index (ACI)**, 0–100 | derived |
| `guhvi` | **GUHVI** = (HEI + HSI + ACI) / 3 | derived |
| `guhvi_class` | Class 1–5, at the study region's own quintiles | derived |
| `guhvi_class_5_most_vulnerable` | Sample point 0/1. Grid: `pct_urban_heat_guhvi_class_5_most_vulnerable`. City: `pop_pct_urban_heat_guhvi_class_5_most_vulnerable` | derived |

Source: `indicators-ee.yml:86-290`; `_earth_engine_indicators.py:867-2111`;
`docs/Earth-Engine-indicators.md:68-82`.

These are the only two Earth Engine families. There is no tree-canopy, land-cover or
air-quality spatial indicator in legacy.

### G5. Policy-review indicators (report default; scoring needs a completed checklist)

These are city-grain and non-spatial. They are scored from the GOHSC policy checklist xlsx
(`policy_review:` key; checklist format v2.0.x).

| Missing indicator | Grain | Meaning |
|---|---|---|
| Policy **presence** score | city | Measures with at least one policy identified ÷ measures (/32) |
| Policy **quality** score | city | Alignment × measurability score summed over measures (/62) |
| Per-measure ratings: `identified`, `aligns`, `measurable` | city × measure | ✔ / ✘ / ✔/✘ / – for each of the 32 measures |
| POS policy + spatial pairing | city | Public-open-space checklist shown beside `pop_pct_access_500m_public_open_space_large_score` |
| PT policy + spatial pairing | city | Public-transport checklist shown beside `pop_pct_access_500m_pt_gtfs_freq_20_score` |
| Scorecard policy summaries (12) | city | Metropolitan transport policy, air-pollution policy, PT access to employment, employment distribution, parking restrictions, minimum POS access, street connectivity, pedestrian infrastructure + targets, cycling infrastructure + targets, housing density, PT access + use targets, transport-expenditure transparency |
| Context items | city | Levels of government; expected environmental disasters (9 types) |

The 32 measures fall into these topics:

| Topic | Measures |
|---|---|
| Integrated city planning | 6 |
| Walkability and destination access | 17 |
| Public transport | 3 |
| Public open space | 1 |
| Nature-based solutions | 2 |
| Urban air quality | 2 |
| Climate disaster risk reduction | 1 |

Source: `policy_report.py:131-386`; `configuration/templates/policies.yml`;
`ghsci.py:4088-4160`. The "evidence-informed threshold" rating and the 25-city policy
reference (presence 15.5, quality 25.5) are commented out in legacy, so they are not needed.

### G6. Custom-areas aggregation grain (OPT-IN: `custom_aggregations:`)

This is not a single indicator but a **fourth grain**. The user supplies polygons, for
example school districts, suburbs or OSM-derived areas. Legacy then writes the indicator set
for each area to `indicators_<name>`:

- the basics;
- the core `pct_access_500m_*` / `local_*` set, or its `pop_*` form when area-weighted;
- every opt-in family in §4.

It also adds `grid_count` / `area_count`. Areas can be built from points, from the grid, or
from another aggregation.

GHSCI now has this grain as `custom_area`; see the status at the top.

Source: `_12_aggregation.py:666-948`; schema `custom_aggregations` (lines 182-235).

### G7. Scorecard context statistics (OPT-IN)

Gini, HDI and GDP per capita, at city grain. These are external values typed into
`reporting.optional_scorecard_context_statistics` (`ghsci.py:4088-4270`). Low value; they
can be handled as report metadata.

---

## 4. Tier 2 gaps: only on legacy `cycling-2025` (4.17.0, unreleased)

All of these are opt-in in legacy. Their names are **config-driven patterns**, so the column
count depends on the destinations, distance bands and measures configured.

### G8. Configurable walking accessibility, `sp_walk_*`

**Gate:** a region `accessibility:` block (`_pedestrian_accessibility.py:130-151`).

**Distance bands:** set by `accessibility.pedestrian.distances`. The default is [500];
documented examples use 500, 1000, 2000 and 5000.

**Default destinations** (`_accessibility_spec.py:59-100`):

| Name | Category / variant | Status in GHSCI |
|---|---|---|
| `fresh_food_market` | food / strict | exists |
| **`fresh_food_pooled`** | food / lenient | **new**: market, supermarket or convenience store |
| `public_open_space_large` | open space / strict | exists |
| `public_open_space_any` | open space / lenient | exists |
| `pt_frequent` | transport / strict | exists, as GTFS headway ≤ 20 |
| `pt_any` | transport / lenient | **semantic clash**: here it means OSM/custom stops only, not best-of-GTFS/OSM |

**Missing indicators:**

| Pattern | Grain | Meaning |
|---|---|---|
| `sp_walk_nearest_node_[d]` | sample point | Network distance to nearest `[d]`, censored at the search distance |
| `sp_walk_access_[d]_[x]m` | sample point | 1/0: `[d]` within `[x]` m, **for every band** |
| `pct_access_walk_[d]_[x]m` / `pop_pct_access_walk_[d]_[x]m` | grid / city | % with access at each band |
| **`avg_walk_dist_[d]`** / **`pop_avg_walk_dist_[d]`** | grid / city | **Mean** nearest distance. GHSCI has distance only at sample point |
| **`sp_walk_access_all_strict_[x]m`**, **`sp_walk_access_all_lenient_[x]m`** (+ `pct_` / `pop_pct_`) | all | All categories (food, open space, PT) reachable, strict or lenient variants |
| `sp_walk_access_all_[set]_[variant]_[x]m` | all | Same, for a user-defined combined set |
| **`activity_centre_local`**, **`activity_centre_complete`** (as destinations: `sp_walk_nearest_node_activity_centre_[tier]`, `sp_walk_access_activity_centre_[tier]_[x]m`, + aggregates) | all, plus a node layer | A network node whose 400 m walk-shed contains a lenient (local) or strict (complete) member of every category. **ON by default** once the block exists |
| `sp_walk_beyond_[d]_[x]m`, `pct_beyond_walk_…`, `pop_pct_beyond_walk_…` | all | Disamenity: nearest `[d]` is further than `[x]` m. No default disamenity; any spec with `direction: avoid` |
| `sp_walk_count_[set]__[sub-type]_[x]m`, `avg_count_walk_…` | sample point / grid | Number of destinations of each sub-type within `[x]` m. No default set |
| `sp_walk_diversity_[set]_[x]m`, `avg_diversity_walk_…` | sample point / grid | Normalised Shannon diversity (0–1) of sub-types reachable |
| `sp_walk_richness_[set]_[x]m`, `avg_richness_walk_…` | sample point / grid | Share (0–1) of a set's sub-types reachable |

**Size at defaults.** At the default single 500 m band this is 8 destination names (6 specs
+ 2 activity centres) and 2 composites, giving about **18 columns per grain (~54 total)**.
At four bands it is about 48 sample-point columns, roughly tripled across grains.

**Already covered.** For the overlapping destinations at 500 m, GHSCI's
`sp_access_*_score` set already covers the single-band case. What is genuinely new is:

- multiple distance bands;
- grid- and city-grain average distance;
- `fresh_food_pooled`;
- the all-strict and all-lenient composites;
- activity centres;
- beyond, count, diversity and richness.

### G9. Straight-line (euclidean) catchments, `sp_euclid_*`

**Gate:** `accessibility.euclidean.destinations`. There are **no default destinations**;
the user supplies each one, for example police within 15 km or fire stations within 75 km,
from a file or a layer.

| Pattern | Grain | Meaning |
|---|---|---|
| `sp_euclid_dist_[d]` | sample point | Straight-line distance to nearest `[d]` |
| `sp_euclid_access_[d]_[x]m` / `sp_euclid_beyond_[d]_[x]m` | sample point | 1/0 within / beyond `[x]` m |
| `pct_access_euclid_…`, `pct_beyond_euclid_…`, `avg_euclid_dist_[d]` | grid | Means |
| `pop_pct_access_euclid_…`, `pop_pct_beyond_euclid_…`, `pop_avg_euclid_dist_[d]` | city | Population-weighted |

This also needs a capability GHSCI lacks: **user-supplied destination datasets**.

### G10. Cycling accessibility (Level of Traffic Stress)

**Gate:** `cycling_indicators:`. **Bands:** 500 / 1000 / 2000 / 5000 m by code default
(the template uses 2000 and 5000). **Destinations** are the same 6 as G8, plus activity
centres and composites.

**Network measures** (the `[m]` infix):

| Measure | Infix | Default |
|---|---|---|
| Low-stress (LTS ≤ 2) | `safe_` | **ON** (headline) |
| Danger-weighted, full network | none | **ON** |
| LTS 1 only | `lts1_` | opt-in |
| Low-stress, ride-only (no dismounting) | `ride_` | opt-in |
| Dismount-dependence contrast | `dmgap_` | opt-in |

**Missing indicators:**

| Pattern | Grain | Meaning |
|---|---|---|
| `sp_cycle_[m]nearest_node_[d]` | sample point | Cycling network distance to nearest `[d]` under measure `[m]` |
| `sp_cycle_[m]access_[d]_[x]m` | sample point | 1/0 reachable within `[x]` m |
| `sp_cycle_[m]access_all_[variant]_[x]m` (+ named sets) | sample point | All categories reachable by bike |
| `sp_cycle_[m]nearest_node_activity_centre_[tier]`, `…access_activity_centre_[tier]_[x]m` | sample point | Bike access to activity centres |
| `sp_cycle_dmgap_extra_[d]` | sample point | Extra metres needed to avoid dismounting |
| `sp_cycle_dmgap_access_[d]_[x]m` | sample point | Access that exists only because the rider may dismount |
| `pct_access_cycle_[m][d]_[x]m`, `avg_cycle_dist_[m][d]`, `pct_access_cycle_dmgap_…`, `avg_cycle_extra_dmgap_[d]` | grid | Means |
| `pop_pct_access_cycle_…`, `pop_avg_cycle_dist_…`, `pop_…dmgap_…` | city | Population-weighted |
| Network-edge attributes: `lvl_traf_stress` (LTS 1–4), `bike_facility`, `maxspeed_kmh`, `adt`, `bike_permitted`, `foot_dismount` | network edge | Mapped layer: stress class, infrastructure class, speed, traffic, permission |
| `cycling_dismount_priority`: `dm_pop_served`, `dm_pop_dependent`, `dm_specs` | network edge | Ranking of walked links by the population whose route depends on them (opt-in) |

**Size at defaults.** With 2 measures × 8 destinations × 4 bands + composites, this is
about **96 sample-point columns, roughly tripled across grains**.

**Not stored.** Network summary statistics (km and % by LTS class) appear only in the
validation HTML, not as stored indicators.

**Prerequisite.** This needs a cycling network with LTS classification. GHSCI builds a
pedestrian network only.

### G11. Walkability variants

**Gate:** `walkability_variants:`.

| Pattern | Grain | Meaning |
|---|---|---|
| `sp_walk_dl_[x]` | sample point | Daily-living score at band `[x]` |
| `sp_walk_idx_[x]` | sample point | Walkability index at band `[x]` |
| `sp_walk_idx_[x]_[set]a` / `…m` | sample point | **Heat-adjusted** walkability, additive (`a`) or attenuated (`m`), using GUHVI or linked heat data |
| `walk_dl_[x]`, `walk_idx_…` / `pop_walk_dl_…`, `pop_walk_idx_…` | grid / city | Aggregates |

Dependencies:

- These read G8 outputs, so G8 must be in place first.
- The heat-adjusted forms also need G4 or G13.
- In legacy, the default destinations lack a `convenience` spec, so this step errors and is
  skipped under defaults (`_12_aggregation.py:1445-1449`).

### G12. Composite indices (Mazziotta–Pareto, MPI/AMPI)

**Gate:** `composite_indices:`. **No default index ships**; the only real one, the Mexicali
ULI, is not in the repo.

This is a framework. The user defines indices, domains and member indicators.

| Pattern | Grain | Meaning |
|---|---|---|
| `sp_index_[name]` | sample point | Index score (100 = reference) |
| `sp_index_[name]_mean`, `_penalty`, `_n` | sample point | Mean level, imbalance penalty, number of contributing indicators |
| `sp_index_[name]__[domain]` | sample point | Domain score |
| `sp_index_[name]__[indicator]` | sample point | Normalised member score |
| `index_[…]` / `pop_index_[…]` | grid / city | Aggregates |
| `[name]_[variant]` | all | Variant index with one member swapped |
| parameters file | artifact | Goalposts, references and weights, for reproducibility |

### G13. Linkage indicators

**Gate:** `linkage_indicators:`. This is a generic join of **externally prepared area
indicators**, for example UTCI thermal comfort, land-use entropy, NDVI, major-road length
or flood-affected population. There are no fixed names; every output is
`[prefix][column]`:

| Grain | Output |
|---|---|
| grid | `[prefix][column]` |
| custom areas | `[prefix][column]` |
| sample point | `sp_[prefix][column]` |
| city | `pop_[prefix][column]` |

This is a capability ("bring your own indicator"), not an indicator list.

### G14. Longitudinal and equity metrics

**Gate:** a series of timepoint runs of one city, compared across grid, custom-area, city
and policy panels.

| Output | Grain | Meaning |
|---|---|---|
| `pp_change`, `diff`, `pct_change` | per indicator × unit × pair | Change between t0 and t1: percentage points for bounded %, absolute or relative otherwise |
| Weighted quantiles p10 / p25 / p50 / p75 / p90 | per indicator × timepoint | Population-weighted distribution |
| Quantile gaps p90−p10, p75−p25, the p90:p10 ratio, and their change | same | Spread |
| `gini`, `shortfall_gini`, `weighted_mean`, and their change | same | Concentration |
| `pop_share_pct` meeting a threshold, and its change | same | Threshold attainment over time |
| `stratum_gap`, `sii`, `rii`, and their change; per-stratum trend slope | per stratum | Stratified equity |
| Policy panel: presence/quality numerator, denominator, % | city × timepoint | Policy over time (needs G5) |

`compare.py` already exists on `main` and gives a side-by-side `difference` and `% change`
between two regions. GHSCI's scenario/compare surface is not built yet.

### Excluded: not indicators

These are not counted as gaps:

- the dashboard's `stats.json` and distributions (presentation statistics);
- the cycling validation report and tiles;
- routing internals (`cost_*`, `lts_imped`);
- scratch tables;
- `lpugs_indicators()`, which is never called in legacy.

---

## 5. Recommended add-list (priority order)

This list assumes "replicate the legacy app" means the **released 4.16.2** first and the
4.17 development branch next.

| # | Add | Family | Grain(s) | Approx. slugs | Legacy default? | New input / capability needed |
|---|---|---|---|---|---|---|
| 1 | `walkability_below_median_pct` | G1 | region | 1 | ON | none |
| 2 | `z_local_nh_population_density`, `z_local_nh_intersection_density`, `z_local_daily_living` | G1 | grid | 3 | ON (report) | none |
| 3 | Destination counts, `dest_per_sqkm`, `dest_per_sqkm_per_10kpop` for the 9 POI categories | G2 | grid, region | ~36 | ON (tables) | none (POIs already ingested) |
| 4 | Policy presence + quality scores, 32 per-measure ratings, 12 scorecard summaries | G5 | region | 2 + 32 + 12 | ON (report; needs checklist) | checklist upload + parser |
| 5 | Custom-areas grain for all indicators | G6 | new grain | (multiplier) | opt-in | user-polygon upload; new `result_grain` |
| 6 | LPUGS access (distance, sample-point score, grid %, city %) + greenery % | G3 | sample point, grid, region | 5 | opt-in | NDVI / Sentinel-2 source |
| 7 | GUHVI: 16 variables (HEI, HSI, ACI, GUHVI, class, class-5 share, and the 10 inputs) | G4 | sample point, grid, region | ~50 | opt-in | Landsat/MODIS/Sentinel/LCZ/WorldPop age/SHDI/IMR sources |
| 8 | Multi-band walking access + average distance (`sp_walk_access_*_[x]m`, `avg_walk_dist_*`, `pop_avg_walk_dist_*`) | G8 | all | ~6 destinations × bands × 3 | 4.17, opt-in | none (same network) |
| 9 | `fresh_food_pooled`, `all_strict`, `all_lenient`, `activity_centre_local`, `activity_centre_complete` | G8 | all | ~5 destinations × bands × 3 | 4.17, opt-in | none |
| 10 | Count / diversity / richness of destination sets; beyond (disamenity) | G8 | sample point, grid, region | config-driven | 4.17, opt-in | user-defined destination sets |
| 11 | Straight-line catchments (`sp_euclid_*` and aggregates) | G9 | all | config-driven | 4.17, opt-in | user-supplied destination files |
| 12 | Cycling LTS network attributes + cycling access (`safe_`, danger-weighted; optional `lts1_`, `ride_`, `dmgap_`) | G10 | edge, all | ~96 × 3 at defaults | 4.17, opt-in | cycling network + LTS classifier |
| 13 | Walkability variants, incl. heat-adjusted | G11 | all | config-driven | 4.17, opt-in | needs #8; heat variants need #7 or #15 |
| 14 | Composite-index framework (MPI/AMPI) | G12 | all | config-driven | 4.17, opt-in | index definition config |
| 15 | Linkage of external indicators | G13 | all | config-driven | 4.17, opt-in | external area-indicator upload |
| 16 | Longitudinal change + equity metrics | G14 | per series | config-driven | 4.17, opt-in | multi-timepoint projects |

### Decisions to settle before authoring (naming only, not methods)

1. **Scope cut.** The question is whether to replicate only the released 4.16.2 (rows 1–7)
   or also the unreleased 4.17 branch (rows 8–16), which is still changing.
2. **Multi-band naming.** Core GHSCI slugs hard-code `500m`, as legacy does. Multi-band
   access needs either one slug per band or a band-parameterised family. GHSCI's "different
   formula → different slug" rule does not settle whether a distance band counts as a
   different formula.
3. **`pt_any` clash.** Legacy 4.17 uses `pt_any` for two different things: the best of
   GTFS and OSM in the core set, and OSM/custom stops only in `sp_walk_*`. GHSCI should give
   these two concepts distinct names.

### Legacy inconsistencies to be aware of

- The data dictionary omits some columns the code produces: `pop_pct_beyond_euclid_*`,
  `pop_avg_count_walk_*`, `pop_avg_diversity_walk_*`, `pop_avg_richness_walk_*`, every
  `dmgap_` / `ride_` variable, walkability variants and linkage.
- Custom areas get grid-style names (`pct_access_walk_*`), although the dictionary says
  `pop_`.
- Without GTFS, the "strict" composites (`all_strict`, `activity_centre_complete`) silently
  fall back to `pt_any`.
