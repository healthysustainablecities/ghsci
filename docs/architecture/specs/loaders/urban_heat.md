---
loader_class: UrbanHeatLoader
module: ghsci.loaders.builtins.urban_heat
integration_role: urban_heat
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [heat_season, landsat_hot_season, raster_grid, region, s2_hot_season]
optional_upstream_loaders: []
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: [albedo, cdr, heat_land_share, hot_season_end, hot_season_start, imr, lcz_rank, legacy_adaptive_capability_index, legacy_exposure_index, legacy_guhvi, legacy_guhvi_class, legacy_sensitivity_index, lst_c, ndbi, ndvi_hot, pop_density, popv_pct, shdi]
parameters_model: UrbanHeatLoaderParams
parameters_fields:
  [
    acquisition_region_record_ref,
    age_countries,
    buffer_m,
    buffered_wkt,
    fetch_cache_dir,
    legacy_scale_m,
    method,
    metric_crs,
    population_sha256,
    region_record_ref,
    region_wkt,
    window,
    year,
  ]
expectation_set: UrbanHeatExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# UrbanHeatLoader specification

## 1. Purpose

`UrbanHeatLoader` runs legacy's urban heat vulnerability index (GUHVI) on legacy's two
grids and writes its inputs and results as layers on the project's grid
([ADR 0028](../../../adr/0028-grid-values-are-stored-as-raster-files.md)) and the season as
observations on the region ([ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)).
It has two methods, both legacy's: `legacy_ee` (Earth Engine, legacy's own data, the
default) and `legacy_open` (the same method on open copies of the data). The code is
`ghsci.loaders.builtins._urban_heat_legacy`.

It searches no scene and builds no composite: the season is
[`HeatSeasonLoader`](heat_season.md)'s, and the two hot-season rasters are layers built
by [`LandsatHotSeasonLoader`](landsat_hot_season.md) and
[`S2HotSeasonLoader`](s2_hot_season.md), read through `ghsci.loaders.builtins._imagery_layers.Layer`.

## 2. Identity

- **Integration role** — `urban_heat`
- **Provider** — `derived` (under `legacy_open` downloads the age structure and the water
  polygons when it resolves its sources and reads the zone map over HTTP during `derive`,
  and GRDI from a copy the deployment keeps; under `legacy_ee` reads Earth Engine; no
  download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `raster_grid`, `heat_season`, `landsat_hot_season`,
  `s2_hot_season`
- **Produces** — no features or relationships. As grid layers legacy's ten inputs:
  `lst_c` (°C), `albedo`, `ndvi_hot`, `ndbi`, `lcz_rank` (1 to 17), `pop_density` (people
  per km²), `popv_pct` (percent), `cdr`, `shdi` and `imr` (0 to 100, higher meaning more
  deprived); `heat_land_share` (0 to 1); and legacy's five results,
  `legacy_exposure_index`, `legacy_sensitivity_index`, `legacy_adaptive_capability_index`,
  `legacy_guhvi` (0 to 100) and `legacy_guhvi_class` (its quintile class). As
  observations on the region `hot_season_start`, `hot_season_end` (text, ISO dates; the end is the day after the
  season).
- **Runs when** — every project, under the project's heat method; the data source is
  registered with the `custom` role, as the other derived chain links
- **Fails how** — optional (`required=False`). An outage fails a layer loader, and this
  step is skipped: it never runs without its layers. An outage of one of its own inputs
  fails this step. Either way the phase succeeds with a warning, earlier values stay
  current, and the next run tries again

## 3. Configuration parameters

`UrbanHeatLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets
`method` from `urban_heat.method`, and the region refs and `fetch_cache_dir`; the rest is
injected by `resolve_runtime_params`.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `method` | `legacy_open` \| `legacy_ee` | — | always | Where legacy's inputs are read. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region: where the season is written. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the layers cover (the buffered one when a buffer is set). |
| `fetch_cache_dir` | `str` \| `None` | `None` | — | The shared download store's root, where WorldPop's files and the water polygons are kept. Out of the reuse key. Without it the age files are checked in a temporary folder and `derive` downloads them again, and `legacy_open` stops (the water polygons must be kept). |
| `year` | `int` (2017-2100) \| `None` | `None` | — | Injected from `heat_season`: the season's year, the age structure's. |
| `window` | `[str, str]` \| `None` | `None` | — | Injected from `heat_season`: the season's window. |
| `metric_crs` | `str` \| `None` | `None` | — | Injected from `heat_season`: legacy's grids' CRS. |
| `legacy_scale_m` | `float` \| `None` | `None` | — | Injected from `heat_season`: legacy's grid side. |
| `age_countries` | `list[str]` \| `None` | `None` | — | Injected: the countries the acquisition region reaches, which choose WorldPop's files. |
| `region_wkt`, `buffered_wkt` | `str` \| `None` | `None` | — | Injected: the region and the acquisition region (EPSG:4326). |
| `buffer_m` | `float` \| `None` | `None` | — | Injected: the region's buffer, from the buffered region feature (0 without one). |
| `population_sha256` | `str` \| `None` | `None` | — | Injected: the digest of the population raster `raster_grid` read in this apply, so a raster whose bytes changed under identical grid rows re-keys heat. |

## 4. Behavior

Before the reuse key is composed, on every apply:

1. `resolve_runtime_params` reads `heat_season`'s window, year, metric CRS and scale
   (`ValueError` naming `heat_season` when it did not run), the region, its buffer, the
   countries the acquisition region reaches and the population raster's digest.
2. `resolve_source_with_context` resolves the loader's own inputs, one part each, which
   the runner pins for the project ([ADR 0024](../../../adr/0024-source-pins.md)). Every
   part's selector holds the method and the scale (`urban_heat_*_legacy_v1`).
   - `legacy_open`:
     - `grdi`: the deployment's GRDI copy, by its files' SHA-256, or
       `tagged_digest("grdi_absent", year)` when it has none. A pin of no copy stays so
       when an operator adds one later: the project gets it through "Check for source
       updates". A pinned copy that is gone fails with `source_pin_unavailable`
       ("GRDI v1").
     - `lcz`: the zone map, a published Zenodo file that never changes: its address and
       version name it, and nothing is read to resolve it.
     - `age_structure/<ISO3>`, one part per country in `age_countries`: that country's
       WorldPop R2025A files for the year (or its last), downloaded into the shared store
       (or found kept there) and named by their SHA-256. A pinned country WorldPop now
       serves other bytes of fails with `source_pin_unavailable`; an update check
       downloads them again. With the cache off the files are checked in a temporary
       folder and downloaded again by `derive`.
     - `water`: OpenStreetMap's water polygons (864 MB), kept in the shared store, by the
       kept download's day and SHA-256. The pin also carries that SHA-256 as its
       `content_sha256`, so the store's size budget keeps the file; a pin made before
       that gains it on the next run that finds the file still there.
   - `legacy_ee`: `heat_assets` (the `GUHVI` assets' `updateTime`), `lcz` and
     `age_structure` (the image ids of `RUB/RUBCLIM/LCZ` and `WorldPop/GP/100m` over the
     buffer's bounds).

   A pinned part reads nothing when resolved; `derive` checks it is still served and fails
   with `SourcePinUnavailable` naming the dataset when it is not. The season and its scenes
   are the layers' pins: a change reaches a layer loader only through the update check,
   and its rewritten feature re-keys this one.

The single `derive` step:

1. Legacy's two grids (`ghsci.imagery.legacy_grid`) on the region and its buffer in
   `metric_crs` at `legacy_scale_m`.
2. The four satellite layers from the composites' `cells.tif` and `lattice.tif`. A
   composite built under another method, for another season or on other grids is refused
   (`ValueError` naming it), never resampled.
3. Population density from the raster `raster_grid` read in this apply (its resolved
   `source_path`; `ValueError` without one): the people inside each of legacy's squares, a
   pixel it cuts giving its share, over the square's geodesic area, so the raster's
   resolution does not decide it. It stands for legacy's 1 km `POPD` (`legacy:1491`).
   NoData means what the grid's `nodata_policy` says: nobody under `zero`; otherwise
   unknown, and left out of both the people and the area. It is scored on its smallest
   and largest value over the squares whose centre is in the region (`legacy:1892`).
4. The climate zone rank, the vulnerable share, the child dependency ratio, SHDI, IMR and
   each cell's land share from `ghsci.imagery.heat_inputs`:
   - `legacy_open`: Zenodo's zone map, WorldPop R2025A, the operator's GRDI copy
     (`<storage.reference_dir>/grdi`, [`DEPLOY.md`](../../../DEPLOY.md), each file's
     sha256 checked) and OpenStreetMap's water polygons. The two age figures by legacy's
     recipe (`legacy:1503-1650`): each age band and the release's total population read
     at the cell as Earth Engine reads them, then the share under 5 or 65 and over of the
     total, and the children over the working ages, each over the total; no figure where
     the total is 0, nor where a figure is exactly 0.
   - `legacy_ee`: legacy's Earth Engine recipes (`RUB/RUBCLIM/LCZ`, `WorldPop/GP/100m`,
     the `GUHVI` SHDI, IMR and coastline assets), whose ranges (all inputs but
     population) come from Earth Engine in one request.
5. `legacy_heat_index.index` turns them into scores, the three sub-indices, the index and
   its quintile classes. Without the dependency ratio, SHDI or IMR (no WorldPop, no GRDI
   copy) there is no adaptive capability, index or class (legacy always has all three),
   and `details_json.no_index` names what is missing.
6. A project cell takes the coverage-weighted mean of the legacy cells it touches; the
   class and the zone rank the one covering most of it.
7. The season is written on the region (`hot_season_start`, `hot_season_end`) and in the
   lineage of every observation and layer. A cell with no value is null. A key
   with no value in any cell is not written, and what an earlier run wrote for it is
   removed (`retired_grid_layers`): the grid is another loader's, so nothing
   else would.

`details_json` holds the method, the metric CRS, the scale, the window (`hot_season`),
the inputs read (under `legacy_open` WorldPop's and GRDI's details too), the composites'
scene ids per collection, the ranges, the quintiles, `not_checked_against_legacy` (why the
run is outside what was measured against legacy, or `null`), `no_index` when it applies,
and `keys_written`.

## 5. Validation & expectations

`UrbanHeatExpectations.expected_min_observations = 0`: a region no WorldPop country
reaches, or a deployment without its GRDI copy, writes none of those keys, and the
indicators that need them are not scheduled.

## 6. Error conditions

- `heat_season` did not run, or the region refs are absent from the region loader's
  results (`ValueError`).
- An upstream does not carry exactly one layer feature, or a composite was built under
  another method, season or grid (`ValueError`).
- `raster_grid` has no resolved raster (`ValueError`).
- `legacy_open` with no shared download store or the cache off (`ValueError`: the water
  polygons must be kept).
- A read of the zone map fails after its retries (`rasterio.errors.RasterioIOError`), or a
  WorldPop download fails with anything but a 404 (`DownloadHTTPError`), or returns
  something that is not a WGS84 GeoTIFF (`ValueError`).
- A file in the GRDI copy is not GRDI v1's: its sha256 differs (`ValueError`).
- A pinned input no longer served as pinned (`SourcePinUnavailable`).
- Earth Engine unavailable or not configured, under `legacy_ee` (`EarthEngineUnavailable`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Legacy's index on Earth Engine (`legacy_ee`) and on open data (`legacy_open`) | Built |
| The method as a setting (`urban_heat.method`) | Built |
| Block-wise composites for metropolitan regions | Planned, if memory requires |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Liang (2001), *Remote Sensing of Environment* 76:213; Smith (2010), *Landsat 7 albedo* note
- Demuzere et al. (2022), *Earth System Science Data* 14:3835, [zenodo.8419340](https://doi.org/10.5281/zenodo.8419340)
- WorldPop, [10.5258/SOTON/WP00842](https://doi.org/10.5258/SOTON/WP00842) (age structure)
- CIESIN, Columbia University (2022), *Global Gridded Relative Deprivation Index (GRDI), Version 1*,
  NASA SEDAC, [10.7927/3xxe-ap97](https://doi.org/10.7927/3xxe-ap97)
- Global Data Lab, [Subnational Human Development Index](https://globaldatalab.org/shdi/), v4.0
