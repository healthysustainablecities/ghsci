---
loader_class: HeatSeasonLoader
module: ghsci.loaders.builtins.heat_season
integration_role: heat_season
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: [heat_season]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: HeatSeasonParams
parameters_fields:
  [acquisition_region_record_ref, buffered_wkt, default_year, feature_type_id, fetch_cache_catalog_path, fetch_cache_dir, fetch_cache_enabled, method, metric_crs, region_record_ref, region_wkt, scale_m, year]
expectation_set: HeatSeasonExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# HeatSeasonLoader specification

## 1. Purpose

`HeatSeasonLoader` finds legacy's hot season, its year and the metric CRS for heat
(`legacy_open`, `legacy_ee`) and pins them. The two hot-season composites
([`landsat_hot_season`](landsat_hot_season.md), [`s2_hot_season`](s2_hot_season.md))
and [`urban_heat`](urban_heat.md) name it as an upstream and read all three from it, so
the four agree and a rerun reads no MODIS. It writes no file and no observation.

## 2. Identity

- **Integration role** — `heat_season`
- **Provider** — `derived` (reads MODIS before the reuse key; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`
- **Produces** — exactly one feature of type `heat_season` (`source_record_ref`
  `heat_season`): the region, with the window, the twelve monthly means, the scale, the
  method, the metric CRS and the year as attributes
- **Runs when** — every project, under the project's heat method.
- **Fails how** — optional (`required=False`): its dependants are skipped and the run
  ends partial.

## 3. Configuration parameters

`HeatSeasonParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `heat_season` feature type. |
| `year` | `int` (2017-2100) \| `None` | `None` | one of `year`, `default_year` | The study year the project sets; the season is ranked on the five years before it. Refused while its season runs. |
| `default_year` | `int` (2017-2100) \| `None` | `None` | one of `year`, `default_year` | The project's target year: the latest ended season up to it is used (at most two years back; a year whose season cannot have ended is not read). The year found is kept in the pin. |
| `method` | `legacy_open` \| `legacy_ee` | — | always | Where MODIS is read. |
| `metric_crs` | `str` \| `None` | `None` | — | The project's metric CRS, where legacy measures the region's area; unset, the region's UTM zone (resolved before the reuse key). |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The buffered region. |
| `region_wkt`, `buffered_wkt` | `str` \| `None` | `None` | — | Injected. Not settings. |
| `scale_m` | `float` \| `None` | `None` | — | Injected: 100 for a region under 25 km² in `metric_crs`, else 1000. |
| `fetch_cache_dir`, `fetch_cache_catalog_path`, `fetch_cache_enabled` | | | — | Where `legacy_open` keeps the monthly means. Not in the reuse key. |

## 4. Behavior

Legacy's `legacy:1186-1300`: per calendar month, the warmest MODIS `MOD11A1` day
temperature of each pixel over the five years before `year`, averaged over the region
simplified by 100 m, at `scale_m`; the season is the four consecutive months with the
highest mean (`ghsci.imagery.modis.season`), the first day of the first and the day after
the last, crossing December when it does.

- `legacy_open`: MODIS from Planetary Computer (`ghsci.imagery.modis.kept`), kept per
  region, year, CRS and scale in the shared download store.
- `legacy_ee`: legacy's expression on Earth Engine (`ghsci.imagery.heat_ee`), one request.

## 5. Validation & expectations

`HeatSeasonExpectations.expected_min_features = 1`.

## 6. Error conditions

- A month without a value over the region raises `ValueError` naming it (legacy skips it).
- A season that has not ended (its end after today) raises `ValueError` with both dates.
- Earth Engine unavailable or not configured: `EarthEngineUnavailable`.

Source pin ([ADR 0024](../../../adr/0024-source-pins.md)): one part (`""`), the window
and the monthly means. Its selector is the method, year, metric CRS, scale and region; a
pinned season is returned without any read.

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Legacy's season, open and Earth Engine | Built, not selectable |
| Selectable through heat's method | Planned (slice 5 of the design) |

## 8. References

- [Design](../../../superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
