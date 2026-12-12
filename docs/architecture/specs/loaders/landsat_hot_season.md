---
loader_class: LandsatHotSeasonLoader
module: ghsci.loaders.builtins.hot_season
integration_role: landsat_hot_season
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [heat_season, region]
optional_upstream_loaders: []
produces_feature_types: [landsat_hot_season]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: HotSeasonParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, albedo_source, buffered_wkt, feature_type_id, fetch_cache_catalog_path, fetch_cache_dir, fetch_cache_enabled, legacy_scale_m, method, metric_crs, monthly_tasmax, region_record_ref, region_wkt, season, season_start_month, window, year]
expectation_set: HotSeasonExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# LandsatHotSeasonLoader specification

## 1. Purpose

`LandsatHotSeasonLoader` is a layer loader: it builds the hot season's Landsat composite
of land surface temperature and albedo, keeps it as a file of the project, and emits one
feature that points to it. It writes no observation.
[`UrbanHeatLoader`](urban_heat.md) names it as an upstream and measures the file, with
[`S2HotSeasonLoader`](s2_hot_season.md)'s. The two hot-season loaders share one module,
`ghsci.loaders.builtins.hot_season`, and everything but the sensor: the season, the
climate kept in the download store, the source, the cache and the sentinel are specified
in [`s2_hot_season.md`](s2_hot_season.md) and hold here unchanged.

## 2. Identity

- **Integration role** — `landsat_hot_season`
- **Provider** — `derived` (reads CHELSA and the scene catalogue over HTTP before the
  reuse key, and Landsat scenes during `derive`; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`
- **Produces** — exactly one feature of type `landsat_hot_season` (`source_record_ref`
  `landsat_hot_season`), the layer's sentinel; no relationships, no observations
- **Runs when** — always; the data source is registered with the `custom` role and is not
  credited (the credit for the imagery is on the `urban_heat` source)
- **Fails how** — optional (`required=False`), as `s2_hot_season`

## 3. Configuration parameters

`HotSeasonParams` (Pydantic v2, `extra="forbid"`, frozen), which the two hot-season
loaders share: every field of [`s2_hot_season.md`](s2_hot_season.md) section 3 but its
last three (`stac_url`, `collection`, `max_scene_cloud_pct`), with the same semantics.
`feature_type_id` is the `landsat_hot_season` type. The catalogue is Microsoft Planetary
Computer's and the collection `landsat-c2-l2`, neither a parameter
(`ghsci.imagery.landsat`).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `landsat_hot_season` feature type. |
| `year` | `int` (2017-2100) \| `None` | `None` | — | As `s2_hot_season`. |
| `season` | `chelsa_tasmax` \| `fixed` | `chelsa_tasmax` | — | As `s2_hot_season`. |
| `season_start_month` | `int` (1-12) | `6` | — | As `s2_hot_season`. |
| `region_record_ref` | `str` | `project_region` | — | As `s2_hot_season`. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | As `s2_hot_season`. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | Injected. Not a setting. |
| `monthly_tasmax` | 12 `float`s \| `None` | `None` | — | Injected. Not a setting. |
| `fetch_cache_dir` | `str` \| `None` | `None` | — | Injected by the resolver. Not in the reuse key. |
| `fetch_cache_catalog_path` | `str` \| `None` | `None` | — | Injected by the resolver. Not in the reuse key. |
| `fetch_cache_enabled` | `bool` | `True` | — | Injected by the resolver. Not in the reuse key. |
| `method` | `reviewed` \| `legacy_open` \| `legacy_ee` | `reviewed` | — | `reviewed`: the composite below. A legacy method: legacy's layer, built in `_hot_season_legacy` (section 4, "Legacy methods"). Not yet a setting. |
| `metric_crs` | `str` \| `None` | `None` | — | Legacy methods: injected from `heat_season`, legacy's grid's CRS. |
| `window`, `legacy_scale_m` | | `None` | — | Injected under a legacy method from `heat_season`. Not settings. |
| `albedo_source` | `toa` \| `sr` \| `None` | `None` | — | Injected under a legacy method, Landsat only: `toa` under `legacy_ee` or with a USGS account, else `sr`. |
| `region_wkt`, `buffered_wkt` | `str` \| `None` | `None` | — | Injected under a legacy method. Not settings. |

## 4. Behavior

As `s2_hot_season`, with the sensor's own search, grid and reader:

- **Read.** Every Tier 1 `L2SP` Landsat 8 and 9 scene of the season over the acquisition polygon's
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
  The file's four bands are `["lst_c", "albedo", "lst_c_count", "albedo_count"]`: the two
  means, then the clear readings behind each.
- **File.** `landsat.tif`, kept under a key of the recipe version, the sensor, the grid
  and the scene-id list.

The two loaders find the season each for itself, through the same function and the same
kept climate, so they agree unless a run crosses midnight UTC on the day after a season
ends, between the two; `UrbanHeatLoader` then stops, and the next run agrees.

Under a legacy method, as `s2_hot_season`'s "Legacy methods".

## 5. Validation & expectations

`HotSeasonExpectations.expected_min_features = 1`.

## 6. Error conditions

As `s2_hot_season`, without the file-copy condition; a signed-URL request to Planetary
Computer that fails raises `httpx.HTTPError`.

Source pin: as `s2_hot_season` ([ADR 0024](../../../adr/0024-source-pins.md)): one part
(`""`), the season window and the scene ids, held by the project until "Check for source
updates"; a missing scene is `source_pin_unavailable`.

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Hot-season surface temperature and albedo at 30 m | Shipped |
| The layer on the map and on the Data page | Planned (stages 3 and 4 of the design) |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
