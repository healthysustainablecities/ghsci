---
loader_class: S2HotSeasonLoader
module: ghsci.loaders.builtins.hot_season
integration_role: s2_hot_season
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: [heat_season]
produces_feature_types: [s2_hot_season]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: S2HotSeasonParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, albedo_source, buffered_wkt, collection, feature_type_id, fetch_cache_catalog_path, fetch_cache_dir, fetch_cache_enabled, legacy_scale_m, max_scene_cloud_pct, method, metric_crs, monthly_tasmax, region_record_ref, region_wkt, season, season_start_month, stac_url, window, year]
expectation_set: HotSeasonExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# S2HotSeasonLoader specification

## 1. Purpose

`S2HotSeasonLoader` is a layer loader: it builds the hot season's Sentinel-2 composite of
NDVI and the built-up index (NDBI), keeps it as a file of the project, and emits one
feature that points to it. It writes no observation.
[`UrbanHeatLoader`](urban_heat.md) names it as an upstream and measures the file, with
[`LandsatHotSeasonLoader`](landsat_hot_season.md)'s. The model (a raster an index reads
is a loader of its own, on `NetworkLoader`'s pattern) is the design
`docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`; the shared code is
`ghsci.imagery.layers`, and the two hot-season loaders share one module,
`ghsci.loaders.builtins.hot_season`.

## 2. Identity

- **Integration role** — `s2_hot_season`
- **Provider** — `derived` (reads CHELSA and the scene catalogue over HTTP before the
  reuse key, and Sentinel-2 scenes during `derive`; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`
- **Produces** — exactly one feature of type `s2_hot_season` (`source_record_ref`
  `s2_hot_season`), the layer's sentinel; no relationships, no observations
- **Runs when** — always; the data source is registered with the `custom` role and is not
  credited (the credit for the imagery is on the `urban_heat` source)
- **Fails how** — optional (`required=False`): a catalogue, climate or image outage fails
  this step, `UrbanHeatLoader` is skipped, the phase succeeds with a warning, earlier
  observations stay current, and the next run tries again

## 3. Configuration parameters

`S2HotSeasonParams` (Pydantic v2, `extra="forbid"`, frozen): `HotSeasonParams`, which
the two hot-season loaders share, and three of its own. The resolver sets them from the
`urban_heat` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `s2_hot_season` feature type, created by provisioning. |
| `year` | `int` (2017-2100) | — | always | The hot season's year; the last season that has ended is used. Resolver: `urban_heat.year`, else the project's target year. |
| `season` | `chelsa_tasmax` \| `fixed` | `chelsa_tasmax` | — | How the season is found. Resolver: `urban_heat.season`. |
| `season_start_month` | `int` (1-12) | `6` | — | `fixed`: the first of the four months. Resolver: `urban_heat.season_start_month`, passed only under `fixed`, so a change of it under the climate's season moves no layer. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region: the climate is read over it. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composite covers (the buffered one when a buffer is set). |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | That region's bounds (EPSG:4326), injected by `resolve_runtime_params` for the scene search. Not a setting. |
| `monthly_tasmax` | 12 `float`s \| `None` | `None` | — | Under `chelsa_tasmax`, the region's monthly means, injected by `resolve_runtime_params`. Not a setting. |
| `fetch_cache_dir` | `str` \| `None` | `None` | — | The shared download store the monthly means are kept in, injected by the resolver (`DeploymentConfig.cache.dir_for("climate")`). Not in the reuse key. Without it the means are read on every run. |
| `fetch_cache_catalog_path` | `str` \| `None` | `None` | — | The shared artifact catalog, for the same store. Not in the reuse key. |
| `fetch_cache_enabled` | `bool` | `True` | — | `DeploymentConfig.cache.enabled`. Not in the reuse key. With the cache off the means are read on every run and nothing is kept. |
| `method` | `reviewed` \| `legacy_open` \| `legacy_ee` | `reviewed` | — | `reviewed`: the composite below. A legacy method: legacy's layer, built in `_hot_season_legacy` (section 4, "Legacy methods"). Not yet a setting. |
| `metric_crs` | `str` \| `None` | `None` | a legacy method | The project's metric CRS: legacy's grid. |
| `window`, `legacy_scale_m` | | `None` | — | Injected under a legacy method from `heat_season`. Not settings. |
| `albedo_source` | `toa` \| `sr` \| `None` | `None` | — | Injected under a legacy method, Landsat only: `toa` under `legacy_ee` or with a USGS account, else `sr`. |
| `region_wkt`, `buffered_wkt` | `str` \| `None` | `None` | — | Injected under a legacy method. Not settings. |
| `stac_url` | `str` | Earth Search v1 | — | The STAC API serving the scenes. |
| `collection` | `str` | `sentinel-2-c1-l2a` | — | The Sentinel-2 L2A collection (Collection 1). |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | Scenes at or above this `eo:cloud_cover` are skipped. |

## 4. Behavior

Before the reuse key is composed, on every apply:

1. `resolve_runtime_params` reads the acquisition polygon's bounds and, under
   `chelsa_tasmax`, the twelve monthly means of CHELSA V2.1's 1981-2010 maximum air
   temperature over the unbuffered region (`ghsci.imagery.chelsa.kept_monthly_tasmax`).
   The means are kept in the shared download store, keyed by the region's exact shape
   and CHELSA's release, so they are read once per region, by whichever of the two
   hot-season loaders runs first. A release does not change, so no update mode reads
   them again; clearing downloads does. A month with no temperature over the region
   stops the loader (`ValueError`) and is not kept.
2. `resolve_source_with_context` finds the season (`chelsa.hot_season`): the four
   consecutive months with the highest mean, or the four from `season_start_month`, in
   `year`, or the last such season that has ended by today (UTC). It then searches the
   STAC API for that window's scenes over the acquisition bounds under
   `max_scene_cloud_pct`, sorted by scene id. The window and the scene ids are the
   loader's source (part `""`) and in its reuse key: an identical re-apply writes nothing
   and reads no pixel. The project pins the window and the ids
   ([ADR 0024](../../../adr/0024-source-pins.md)); the pin's selector holds the sensor's
   catalogue, the year, the cloud cap, the acquisition bounds and the season's **start
   month** (the one CHELSA gave, or `season_start_month`), but not the window, which moves
   with today's date. An ordinary rerun asks the catalogue for the pinned ids and fails as
   `source_pin_unavailable` if one is gone; a new or withdrawn scene, or a season that has
   since ended, reaches the project only through "Check for source updates", and then runs
   `derive` again. CHELSA is pinned here, by the month it gave, not by urban heat.

The single `derive` step:

1. No scene: no file. The sentinel is still written, with `path`, `grid`, `layer_key`
   and `size_bytes` null and `reason = "no_scenes"`; `details_json.outcome = "no_scenes"`.
2. Every scene of the season under `max_scene_cloud_pct`, read as the green index
   reads it (`ghsci.imagery.sentinel2.index_pass_on_tiles`, [`ndvi_year.md`](ndvi_year.md)): on a 40 m grid in the
   CRS most scenes carry, on the corner most of them share, from the 40 m average each band's
   file keeps (`nir`, `red` and `swir16`) and the classification at its own 20 m. A file whose
   smaller copies are not declared averages fails the step, naming the file. A pixel counts where
   every classification pixel under it is not in `SCL_EXCLUDED` or water (6). NDVI is
   `(nir - red) / (nir + red)` and NDBI `(swir16 - nir) / (swir16 + nir)`, from reflectance by each
   asset's scale and offset. Scenes of one satellite pass (`s2:datatake_id`) are one observation:
   where their tiles overlap, a pixel comes from the tile that sees most of the grid clear, so
   `scenes_with_clear_pixels` counts passes. Each layer is the mean over
   the season. Every block goes through the shared image block store: the `nir`, `red` and
   classification blocks are the ones the green index keeps, so whichever of the loaders
   runs second downloads none of them, and nor does a second project on the city or a repair.
3. The file holds four bands: the two means, then the clear readings behind each.
4. The file `sentinel2.tif` is kept (Tier 2, with its `meta.json`) under a key of the
   recipe version (`_layer_roles.HOT_SEASON_RECIPE_VERSION`), the sensor, the grid and the scene-id
   list. The window is not in the key: two windows that find the same scenes share one
   file. Every block is read through the shared image block store (`CACHING.md`), so a
   rebuild downloads none the green index or an earlier run already holds.
5. The sentinel is written from `meta.json`, so a run that finds the file writes the
   feature of the run that built it. Its geometry is the acquisition polygon. Its
   attributes, all in the form JSON gives back:

   | Attribute | Holds |
   | --------- | ----- |
   | `path` | the GeoTIFF in the loader's per-project durable store |
   | `bands` | `["ndvi", "ndbi", "ndvi_count", "ndbi_count"]`, in file order |
   | `grid` | `crs`, `west`, `north`, `res`, `width`, `height` |
   | `layer_key` | the key the file was built under |
   | `period` | the season: first day and the day after the last, from this run |
   | `season` | from this run: `rule` (the setting), `start_month`, `monthly_tasmax` (null when fixed) |
   | `scene_ids`, `scenes_found` | the scenes searched |
   | `scenes_with_clear_pixels` | satellite passes that gave a pixel |
   | `size_bytes` | the file's size |
   | `reason` | only when there is no file |

   `details_json` holds the recipe version, the season rule, the window, the scenes
   found, whether the composite was built or found (`composite_cache`) and the outcome.

With the cache catalog bound, a rebuilt file lands in a new folder, so `path` changes, the
sentinel is replaced, and `UrbanHeatLoader` runs again.

### Legacy methods

Under `legacy_open` or `legacy_ee` (heat's legacy routes; not selectable before slice 5
of the design) the loader reads `heat_season` (its optional upstream; without it, or
without `metric_crs`, `resolve_runtime_params` raises `ValueError` naming it) and builds
legacy's layer instead: Landsat 8 Level-2 temperature and albedo (top-of-atmosphere from
Earth Engine or USGS, else surface reflectance), or Sentinel-2 NDVI and NDBI under 90 %
cloud with the QA60 mask, each the mean over `heat_season`'s window. The file is two:
`cells.tif` (squares of `legacy_scale_m` on the metric CRS) and `lattice.tif` (Earth
Engine's EPSG:4326 grid at that scale); bands are each value then its mask
(`lst`, `lst_mask`, `albedo`, `albedo_mask` or `ndvi`, `ndvi_mask`, `ndbi`, `ndbi_mask`).
The pin is the scene ids per collection, its selector the method, CRS, scale, window and
albedo source with the `reviewed` selector's fields; the `reviewed` selector is unchanged.

## 5. Validation & expectations

`HotSeasonExpectations.expected_min_features = 1`: the sentinel is always written, with or
without a file.

## 6. Error conditions

- A region ref is absent from the upstream region loader's results (`ValueError`).
- CHELSA cannot be read after its retries, or has no temperature over the region for a
  month (`ValueError` naming the month).
- The STAC search fails (`httpx.HTTPError`), or a scene read fails after its retries
  (`rasterio.errors.RasterioIOError`).
- A band's file does not declare average copies or holds none at 40 m (`ValueError`).
- `resolve_source_with_context` is called before `resolve_runtime_params` (`ValueError`).
- An abort request stops the composite between passes (`raise_if_aborted`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Hot-season NDVI and NDBI at 40 m, water masked, one reading per pass | Shipped |
| CHELSA's monthly means kept in the shared download store | Shipped |
| The layer on the map and on the Data page | Planned (stages 3 and 4 of the design) |

What it would take to read one layer for green space and urban heat is the method review
[`METHOD_REVIEW_SATELLITE_LAYERS.md`](../../METHOD_REVIEW_SATELLITE_LAYERS.md).

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Karger et al. (2017), *Climatologies at high resolution for the earth's land surface
  areas* (CHELSA V2.1)
