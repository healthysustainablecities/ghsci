---
loader_class: UrbanHeatLoader
module: ghsci.loaders.builtins.urban_heat
integration_role: urban_heat
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [raster_grid, region]
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: [albedo, hot_season_end, hot_season_start, lst_c, ndbi, ndvi_hot, pop_density]
parameters_model: UrbanHeatLoaderParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, max_scene_cloud_pct, metric_crs, monthly_tasmax, region_record_ref, scale_m, season, season_start_month, sentinel2_collection, sentinel2_stac_url, year]
expectation_set: UrbanHeatExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# UrbanHeatLoader specification

## 1. Purpose

`UrbanHeatLoader` builds the satellite and population inputs of the urban heat vulnerability
index (GUHVI) and writes them as observations on the project's grid cells and region. It is
part 1 of the reviewed profile of [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md):
local climate zones, demography, SHDI and IMR come next, then the index.

## 2. Identity

- **Integration role** — `urban_heat`
- **Provider** — `derived` (reads CHELSA and the scene catalogues over HTTP before the reuse
  key, and satellite scenes during `derive`; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `raster_grid`
- **Optional upstreams** — none
- **Produces** — no features or relationships; observations `lst_c` (°C), `albedo`,
  `ndvi_hot`, `ndbi`, `pop_density` (people per km²) on grid cells, and `hot_season_start`,
  `hot_season_end` (text, ISO dates; the end is the day after the season) on the region
- **Runs when** — the project's `urban_heat.enabled` is true (off by default); the data source
  is registered with the `custom` role, as the other derived chain links

## 3. Configuration parameters

`UrbanHeatLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets them from the
`urban_heat` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `year` | `int` (2017-2100) | — | always | The season's year. Resolver: `urban_heat.year`, else the project's target year. The last season that has ended is used. |
| `season` | `chelsa_tasmax` \| `fixed` | `chelsa_tasmax` | — | How the hot season is found. |
| `season_start_month` | `int` (1-12) | `6` | `fixed` | The first of the season's four months. |
| `scale_m` | `float` > 0 | `1000` | — | Side of the squares each layer is averaged over (published 1 km). |
| `metric_crs` | `str` \| `None` | `None` | — | The CRS of those squares, or the local UTM zone. Resolver: the project's `metric_crs`. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region: the extent of the season, and where it is written. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composites cover; the resolver passes the buffered region when a buffer is set. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | That region's bounds (EPSG:4326), injected by `resolve_runtime_params` for the scene searches. Not a setting. |
| `monthly_tasmax` | 12 `float`s \| `None` | `None` | — | The region's CHELSA monthly means, injected by `resolve_runtime_params` under `chelsa_tasmax`. Not a setting. |
| `sentinel2_stac_url` | `str` | Earth Search v1 | — | The STAC API serving the Sentinel-2 scenes. |
| `sentinel2_collection` | `str` | `sentinel-2-c1-l2a` | — | The Sentinel-2 L2A collection. |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | Sentinel-2 scenes at or above this `eo:cloud_cover` are skipped. Not a setting. |

## 4. Behavior

On every apply, before the reuse key is composed, the loader finds the season and searches both
scene catalogues (steps 1-2, then the searches of steps 3 and 4). The season and the scene ids
are the loader's source: `source_update_mode` does not pin them, and they are in the reuse key.
So an identical re-apply writes nothing and reads no pixel, and a new or withdrawn scene, or a
season that has since ended, runs `derive` again.

1. Find the hot season. `chelsa_tasmax` reads CHELSA V2.1's twelve 1981-2010 monthly `tasmax`
   files over the region, takes each month's mean over the pixels the region touches, and starts
   the season at the first of the four consecutive months with the highest mean, running into
   January where it must (`ghsci.imagery.chelsa`). `fixed` starts at `season_start_month`.
2. Take the season of `year`, or the last one that has ended by that apply: a season under way
   would be a different composite.

The single `derive` step, reading the items those searches found:

3. Landsat: every Tier 1 `L2SP` Landsat 8 and 9 scene of the season over the acquisition polygon's
   bounds, from Planetary Computer's `landsat-c2-l2` with an anonymous token per storage account.
   On a 30 m grid in `metric_crs` (nearest), a pixel counts where `QA_PIXEL` bits 0-4
   and 7 (fill, dilated cloud, cirrus, cloud, shadow, water) and `QA_RADSAT` are clear and the
   thermal band has a value. Land surface temperature is the thermal band in °C. Albedo is
   `(0.356 blue + 0.130 red + 0.373 nir + 0.085 swir1 + 0.072 swir2 - 0.0018) / 1.016` on surface
   reflectance. Each layer is the mean over the season.
4. Sentinel-2: every scene of the season under `max_scene_cloud_pct`, on a 10 m grid in
   `metric_crs`. A pixel
   counts where its scene classification is not in `SCL_EXCLUDED` or water (6). NDVI is
   `(nir - red) / (nir + red)` and NDBI `(swir16 - nir) / (swir16 + nir)`, from reflectance by each
   asset's scale and offset. Each layer is the mean over the season.
5. Cache each composite (Tier 2) under a key of the recipe version, the sensor, the grid and the
   scene-id list.
6. Average each layer over the squares of a `scale_m` lattice on multiples of `scale_m` in
   `metric_crs`, from its valid pixels. Under a legacy grid the squares share the cells' corners.
   The composites are in the lattice's CRS on purpose: an average across two CRSs takes each
   square's bounding box in the source, so a rotated CRS would smear each square over its
   neighbours (Las Palmas, EPSG:5635 over UTM: 0.24 °C RMSE in full land squares, against
   0.0025 °C).
7. `pop_density`: the project's `population_total`, each cell counted in the square under its
   centre, over the square's area. Its own observations are read, so it follows the project's
   population source, not a fixed asset.
8. Per project grid cell, the coverage-weighted mean of the squares it touches (exactextract), so a
   cell of any size or lattice takes the 1 km scale.
9. Write the observations (a cell with no valid square gets `quality_flag="null"`). A key with no
   value in any cell is not written. `details_json`: the season and how it was found, each sensor's
   scene ids and cache outcome, the metric CRS, the scale and `keys_written`.

## 5. Validation & expectations

`UrbanHeatExpectations.expected_min_observations = 0`: a sensor with no scene writes none of its
keys, and the indicators that need them are not scheduled.

## 6. Error conditions

- The region refs are absent from the upstream region loader's results (`ValueError` from
  `_upstreams.region_feature`).
- A CHELSA read or a STAC search fails, which fails the apply before any run opens and on an
  otherwise identical re-apply too; or a token request (`httpx.HTTPError`) or a scene read fails
  after its retries (`rasterio.errors.RasterioIOError`, `ghsci.imagery.read.READ_RETRY`).
- `metric_crs` is not metric or does not cover the region (`resolve_metric_crs`).
- An abort request stops a composite between scenes (`raise_if_aborted`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Season, Landsat LST and albedo, Sentinel-2 NDVI and NDBI, population density | Shipped |
| LCZ, demography, SHDI, IMR | Planned (PR 6) |
| GUHVI indicators and the Settings page | Planned (PR 7) |
| `legacy_ee` profile, the MODIS season, TOA albedo | Planned (PR 8b) |
| USGS M2M fallback for scenes Planetary Computer lacks | Planned (PR 8b, with its client) |
| Block-wise composites for metropolitan regions | Planned, if memory requires |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Liang (2001), *Remote Sensing of Environment* 76:213; Smith (2010), *Landsat 7 albedo* note
- Karger et al. (2017), *Scientific Data* 4:170122 (CHELSA)
