---
loader_class: UrbanHeatLoader
module: ghsci.loaders.builtins.urban_heat
integration_role: urban_heat
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [raster_grid, region]
optional_upstream_loaders: []
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: [albedo, cdr, heat_land_share, hot_season_end, hot_season_start, imr, lcz_rank, lst_c, ndbi, ndvi_hot, pop_density, popv_pct, shdi]
parameters_model: UrbanHeatLoaderParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, max_scene_cloud_pct, metric_crs, monthly_tasmax, region_record_ref, scale_m, season, season_start_month, sentinel2_collection, sentinel2_stac_url, year]
expectation_set: UrbanHeatExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# UrbanHeatLoader specification

## 1. Purpose

`UrbanHeatLoader` builds the satellite, land and population inputs of the urban heat
vulnerability index (GUHVI) and writes them as observations on the project's grid cells and
region, in the reviewed profile of [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md).
The index comes next.

## 2. Identity

- **Integration role** — `urban_heat`
- **Provider** — `derived` (reads CHELSA and the scene catalogues over HTTP before the reuse
  key, and satellite scenes, the zone map and the age structure during `derive`; no download
  task), and GRDI from a copy the deployment keeps
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `raster_grid`
- **Optional upstreams** — none
- **Produces** — no features or relationships; observations `lst_c` (°C), `albedo`,
  `ndvi_hot`, `ndbi`, `pop_density` (people per km²), `lcz_rank` (1 to 17), `popv_pct` (percent)
  `cdr` (children per 100 people aged 15 to 64), `shdi` and `imr` (0 to 100, higher meaning
  more deprived) and `heat_land_share` (0 to 1) on grid cells, and `hot_season_start`,
  `hot_season_end` (text, ISO dates; the end is the day after the season) on the region
- **Runs when** — always; the data source is registered with the `custom` role, as the
  other derived chain links
- **Fails how** — optional (`required=False`): a catalogue, climate or image outage fails this
  step only. The phase succeeds with a warning, earlier observations stay current, and the next
  run tries again

## 3. Configuration parameters

`UrbanHeatLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets them from the
`urban_heat` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `year` | `int` (2017-2100) | — | always | The season's year. Resolver: `urban_heat.year`, else the project's target year. The last season that has ended is used. |
| `season` | `chelsa_tasmax` \| `fixed` | `chelsa_tasmax` | — | How the hot season is found. |
| `season_start_month` | `int` (1-12) | `6` | `fixed` | The first of the season's four months. |
| `scale_m` | `float` > 0 | `1000` | — | Side of the squares each layer is averaged over (published 1 km). |
| `metric_crs` | `str` \| `None` | `None` | — | The CRS of those squares, or the region's own UTM zone. The resolver does not set it: in the region's UTM zone the squares are in the scenes' CRS and do not move with the project's. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region: the extent of the season, and where it is written. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composites cover; the resolver passes the buffered region when a buffer is set. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | That region's bounds (EPSG:4326), injected by `resolve_runtime_params` for the scene searches. Not a setting. |
| `monthly_tasmax` | 12 `float`s \| `None` | `None` | — | The region's CHELSA monthly means, injected by `resolve_runtime_params` under `chelsa_tasmax`. Not a setting. |
| `sentinel2_stac_url` | `str` | Earth Search v1 | — | The STAC API serving the Sentinel-2 scenes. |
| `sentinel2_collection` | `str` | `sentinel-2-c1-l2a` | — | The Sentinel-2 L2A collection. |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | Sentinel-2 scenes at or above this `eo:cloud_cover` are skipped. Not a setting. |

## 4. Behavior

On every apply, before the reuse key is composed, the loader finds the season, searches both
scene catalogues (steps 1-2, then the searches of steps 3 and 4) and looks for the deployment's
GRDI files. The season, the scene ids and which GRDI files are missing are the loader's source:
`source_update_mode` does not pin them, and they are in the reuse key. So an identical re-apply
writes nothing and reads no pixel, and a new or withdrawn scene, a season that has since ended,
or a GRDI copy put there later runs `derive` again.

1. Find the hot season. `chelsa_tasmax` reads CHELSA V2.1's twelve 1981-2010 monthly `tasmax`
   files over the region, takes each month's coverage-weighted mean, a border pixel counting by
   the share of it inside (`ghsci.imagery.zonal`), and starts the season at the first of the four
   consecutive months with the highest mean, running into January where it must
   (`ghsci.imagery.chelsa`). `fixed` starts at `season_start_month`.
2. Take the season of `year`, or the last one that has ended by that apply: a season under way
   would be a different composite.

The single `derive` step, reading the items those searches found:

3. Landsat: every Tier 1 `L2SP` Landsat 8 and 9 scene of the season over the acquisition polygon's
   bounds, from Planetary Computer's `landsat-c2-l2` with an anonymous token per storage account.
   The grid is 30 m, in the CRS most scenes carry, on the pixels most of them have
   (`ghsci.imagery.landsat.covering_grid`). Each scene is read on its own pixels, a block at a
   time through the shared image block store (`CACHING.md`), the quality band first: a block with
   no clear pixel is not downloaded. A scene of the next UTM zone is moved onto the grid in
   memory, each grid pixel taking the scene pixel that holds its centre. Nothing is warped
   remotely. A pixel counts where `QA_PIXEL` bits 0-4
   and 7 (fill, dilated cloud, cirrus, cloud, shadow, water) and `QA_RADSAT` are clear and the
   thermal band has a value. Land surface temperature is the thermal band in °C. Albedo is
   `(0.356 blue + 0.130 red + 0.373 nir + 0.085 swir1 + 0.072 swir2 - 0.0018) / 1.016` on surface
   reflectance. Each layer is the mean over the season.
4. Sentinel-2: every scene of the season under `max_scene_cloud_pct`, read as the green index
   reads it (`ghsci.imagery.sentinel2.index_pass_on_tiles`, `greenness.md`): on a 40 m grid in the
   CRS most scenes carry, on the corner most of them share, from the 40 m average each band's
   file keeps (`nir`, `red` and `swir16`) and the classification at its own 20 m. A file whose
   smaller copies are not declared averages fails the step, naming the file. A pixel counts where
   every classification pixel under it is not in `SCL_EXCLUDED` or water (6). NDVI is
   `(nir - red) / (nir + red)` and NDBI `(swir16 - nir) / (swir16 + nir)`, from reflectance by each
   asset's scale and offset. Scenes of one satellite pass (`s2:datatake_id`) are one observation:
   where their tiles overlap, a pixel comes from the tile that sees most of the grid clear, so
   `details_json.sentinel2_scenes_with_clear_pixels` counts passes. Each layer is the mean over
   the season. Every block goes through the shared image block store: the `nir`, `red` and
   classification blocks are the ones the green index keeps, so whichever of the two loaders
   runs second downloads none of them, and nor does a second project on the city or a repair.
5. Cache each composite (Tier 2) under a key of the recipe version, the sensor, the grid and the
   scene-id list. Each is a required artifact of the output manifest, so a reused run keeps it
   from the pruning at the end of the run. A repair (`force_refresh`) builds it again from the
   block store, with no download.
6. Average each layer over the squares of a `scale_m` lattice on multiples of `scale_m` in
   `metric_crs` (the region's own UTM zone), from its valid pixels, each pixel counting by the
   share of it in the square (`ghsci.imagery.zonal`): 40 m and 30 m pixels do not nest in the
   squares, and a composite can be in the next UTM zone.
7. `heat_land_share`: the share of each square's pixels that are land, a cell taking it as it takes
   the layers (step 9). A pixel is land if Sentinel-2 read it clear and not water at least a tenth as
   often as the region's most-seen pixels (the top 5 %, a pass counting once), and only land pixels
   enter steps 5 and 6.
   Scene masks are not enough: under thin cloud a sea pixel can pass as clear land, and with its
   other scenes masked as water that one reading is its whole season (Tallinn: -24 °C). Landsat's
   count cannot say which pixels are land, because its temperature has fixed gaps over dry land
   (Olomouc: 84 % of pixels, as in legacy). Without a Sentinel-2 scene there is no share, and the
   Landsat layers keep every pixel.
8. `pop_density`: the project's `population_total`, each cell split over the squares by the share
   of its area in each, over the square's area. A cell with no such observation counts 0. Its own
   observations are read, so it follows the project's population source, not a fixed asset.
9. Per project grid cell, the coverage-weighted mean of the squares it touches (exactextract), so a
   cell of any size or lattice takes the 1 km scale. An overlap of under a hundred-thousandth of a
   square does not count (10 m² at 1 km: a strip 1 cm wide along a whole side, or 10 cm wide along a
   100 m cell): it is rounding from the cell's trip through EPSG:4326, up to 1.3 mm in EPSG:5635. So
   a cell wholly on a square with no value has none, where a mean over valid pixels would otherwise
   take the neighbour's whole value from that sliver. A cell with a value keeps it. A real cell under
   about 3 m across on a 1 km square would read as having no value.
10. `lcz_rank`: Demuzere et al.'s global map v3.0.0, the window of its own pixels under the lattice
   read from Zenodo in its own CRS, nothing resampled, and cached (Tier 2) by the lattice. A repair
   (`force_refresh` alone) does not read the map again; `force_redownload` does. Each
   square takes the zone covering most of it by exact coverage, the higher zone in a tie, and the
   zone its rank by the heat it keeps, in legacy's order: 17, 11, 12, 13, 14, 9, 6, 16, 7, 4, 5, 10,
   8, 1, 3, 2, 15, from rank 1 to rank 17 (`ghsci.imagery.lcz`). A rank has no mean, so a cell takes
   the rank covering most of it, the higher rank in a tie, from the squares that have one, by the
   rule of step 9, so a cell wholly on a square with no rank has none.
11. `popv_pct` and `cdr`: WorldPop R2025A age structure, 1 km, constrained, both sexes, for `year`
    or 2030 if later. It has no HTTP Range, so each country the acquisition region reaches
    (`countries_reaching`) is downloaded whole, once per deployment (Tier 1): twenty files, one per
    age band. A repair (`force_refresh` alone) does not download them again; `force_redownload`
    does, as for an image block. A country WorldPop has no file for (404) is left out and named in `details_json`. The
    windows are mosaicked on WorldPop's pixels without resampling, no value meaning no people,
    and summed into four groups: under 5, 5 to 14, 15 to 64, 65 and over. A cell takes the
    coverage-weighted mean of each group from WorldPop's pixels directly, not from the squares, and
    `popv_pct` is 100 × (under 5 + 65 and over) / everyone, and `cdr` 100 × under 15 / 15 to 64.
    Both are therefore ratios of people, and a cell with nobody has neither.
12. `shdi` and `imr`: GRDI v1's two components, from `<storage.reference_dir>/grdi`, where an
    operator copies them once ([`DEPLOY.md`](../../../DEPLOY.md)): NASA serves them behind a login,
    so a run does not fetch them. Each file's sha256 is checked. A cell takes the coverage-weighted
    mean of GRDI's own pixels, from its valid ones. Without both files, or outside GRDI's extent,
    neither key is written and `details_json` names what is missing.
13. Write the observations (a cell with no valid square gets `quality_flag="null"`). A key with no
    value in any cell is not written, and what an earlier run wrote for it is retired
    (`retired_observation_scopes`): these rows sit on features other loaders keep, so nothing else
    would.
    `details_json`: the season and how it was found, each sensor's
    scene ids and cache outcome, the metric CRS, the scale, the size of the Sentinel-2 pixels read
    (`sentinel2_resolution_m`), the zone map's version and cache outcome,
    WorldPop's release, year and countries, GRDI's version and missing files, and `keys_written`.

## 5. Validation & expectations

`UrbanHeatExpectations.expected_min_observations = 0`: a sensor with no scene, a region no
WorldPop country reaches, or a deployment without its GRDI copy writes none of those keys, and the
indicators that need them are not scheduled.

## 6. Error conditions

- The region refs are absent from the upstream region loader's results (`ValueError` from
  `_upstreams.region_feature`).
- A CHELSA read or a STAC search fails, on an otherwise identical re-apply too; or a token
  request (`httpx.HTTPError`) or a scene read fails after its retries
  (`rasterio.errors.RasterioIOError`, `ghsci.imagery.read.READ_RETRY`). Each fails this step
  only (see "Fails how").
- A read of the zone map fails after its retries (`rasterio.errors.RasterioIOError`), or a WorldPop
  download fails with anything but a 404 (`DownloadHTTPError`), or returns something that is not a
  WGS84 GeoTIFF (`ValueError`).
- A file in the GRDI copy is not GRDI v1's: its sha256 differs (`ValueError`).
- `metric_crs` is not metric or does not cover the region (`resolve_metric_crs`).
- An abort request stops a composite between scenes (`raise_if_aborted`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Season, Landsat LST and albedo, Sentinel-2 NDVI and NDBI, population density | Shipped |
| LCZ rank, share aged under 5 or 65 and over, child dependency ratio, SHDI, IMR | Shipped |
| GUHVI indicators and the Settings page | Shipped |
| `legacy_ee` profile, the MODIS season, TOA albedo | Planned (PR 8b) |
| USGS M2M fallback for scenes Planetary Computer lacks | Planned (PR 8b, with its client) |
| Block-wise composites for metropolitan regions | Planned, if memory requires |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Liang (2001), *Remote Sensing of Environment* 76:213; Smith (2010), *Landsat 7 albedo* note
- Karger et al. (2017), *Scientific Data* 4:170122 (CHELSA)
- Demuzere et al. (2022), *Earth System Science Data* 14:3835, [zenodo.8419340](https://doi.org/10.5281/zenodo.8419340)
- WorldPop, [10.5258/SOTON/WP00842](https://doi.org/10.5258/SOTON/WP00842) (age structure)
- CIESIN, Columbia University (2022), *Global Gridded Relative Deprivation Index (GRDI), Version 1*,
  NASA SEDAC, [10.7927/3xxe-ap97](https://doi.org/10.7927/3xxe-ap97)
- Global Data Lab, [Subnational Human Development Index](https://globaldatalab.org/shdi/), v4.0
