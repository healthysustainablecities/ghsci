---
loader_class: S2HotSeasonLoader
module: ghsci.loaders.builtins.hot_season
integration_role: s2_hot_season
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [heat_season, region]
optional_upstream_loaders: []
produces_feature_types: [s2_hot_season]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: S2HotSeasonParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, albedo_source, buffered_wkt, collection, feature_type_id, legacy_scale_m, max_scene_cloud_pct, method, metric_crs, region_record_ref, region_wkt, stac_url, window, year]
expectation_set: HotSeasonExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# S2HotSeasonLoader specification

## 1. Purpose

`S2HotSeasonLoader` is a layer loader: it builds legacy's hot-season Sentinel-2
composite of NDVI and the built-up index (NDBI) over [`heat_season`](heat_season.md)'s
window, keeps it as files of the project, and emits one feature that points to them. It
writes no observation. [`UrbanHeatLoader`](urban_heat.md) names it as an upstream and
reads the files, with [`LandsatHotSeasonLoader`](landsat_hot_season.md)'s. The model (a
raster an index reads is a loader of its own, on `NetworkLoader`'s pattern) is the design
`docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`; the shared code is
`ghsci.loaders.builtins._imagery_layers`, and the two hot-season loaders share one module,
`ghsci.loaders.builtins.hot_season`, which delegates to `_hot_season_legacy`.

## 2. Identity

- **Integration role** — `s2_hot_season`
- **Provider** — `derived` (searches the scene catalogue or Earth Engine before the reuse
  key, and reads the scenes during `derive`; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `heat_season`
- **Produces** — exactly one feature of type `s2_hot_season` (`source_record_ref`
  `s2_hot_season`), the layer's sentinel; no relationships, no observations
- **Runs when** — every project, under the project's heat method; the data source is
  registered with the `custom` role and is not credited (the credit for the imagery is on
  the `urban_heat` source)
- **Fails how** — optional (`required=False`): a catalogue, Earth Engine or image outage
  fails this step, `UrbanHeatLoader` is skipped, the phase succeeds with a warning,
  earlier observations stay current, and the next run tries again

## 3. Configuration parameters

`S2HotSeasonParams` (Pydantic v2, `extra="forbid"`, frozen): `HotSeasonParams`, which
the two hot-season loaders share, and the Sentinel-2 search's three. The resolver sets
`method` from `urban_heat.method`.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `s2_hot_season` feature type, created by provisioning. |
| `method` | `legacy_open` \| `legacy_ee` | — | always | `legacy_ee`: legacy's expressions on Earth Engine. `legacy_open`: the same method on open catalogues. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composite covers (the buffered one when a buffer is set). |
| `year` | `int` (2017-2100) \| `None` | `None` | — | Injected from `heat_season`: the season's year. |
| `window` | `[str, str]` \| `None` | `None` | — | Injected from `heat_season`: the season's first day and the day after its last. |
| `metric_crs` | `str` \| `None` | `None` | — | Injected from `heat_season`: legacy's grids' CRS. |
| `legacy_scale_m` | `float` \| `None` | `None` | — | Injected from `heat_season`: legacy's grid side. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | Injected: the acquisition region's bounds (EPSG:4326), for the scene search. |
| `region_wkt`, `buffered_wkt` | `str` \| `None` | `None` | — | Injected: the region and the acquisition region (EPSG:4326). |
| `albedo_source` | `toa` \| `sr` \| `None` | `None` | — | Landsat only; `None` here. |
| `stac_url` | `str` | Earth Search v1 | — | `legacy_open`: the STAC API serving the scenes. |
| `collection` | `str` | `sentinel-2-c1-l2a` | — | `legacy_open`: the Sentinel-2 L2A collection (Collection 1). |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | `legacy_open`: scenes at or above this `eo:cloud_cover` are skipped (legacy's 90). |

None of these but `method` is a setting.

## 4. Behavior

Before the reuse key is composed, on every apply:

1. `resolve_runtime_params` reads `heat_season`'s window, year, metric CRS and scale
   (`ValueError` naming `heat_season` when it did not run), the region and the
   acquisition region, and their bounds. No climate is read.
2. `resolve_source_with_context` returns the project's pin, checked to be still served,
   or with no pin (a first run, a changed selector, or "Check for source updates") the
   window's scenes over the acquisition bounds: under `legacy_open` from the STAC API
   under `max_scene_cloud_pct`; under `legacy_ee` the image ids Earth Engine holds for
   legacy's search (`ghsci.imagery.heat_ee`, under 90 % cloud). The window and the scene
   ids per collection are the loader's source (part `""`) and in its reuse key: an
   identical re-apply writes nothing and reads no pixel. The project pins them
   ([ADR 0024](../../../adr/0024-source-pins.md)); the selector holds the sensor, the
   method, the catalogue (Earth Engine under `legacy_ee`), the search settings, the year,
   the window, the metric CRS, the scale, the albedo source and the acquisition bounds. A
   pinned scene no longer served fails as `source_pin_unavailable`.

The single `derive` step:

1. Legacy's two grids (`ghsci.imagery.legacy_grid`) on the region and its buffer:
   `cells`, squares of `legacy_scale_m` on its multiples in `metric_crs`, and `lattice`,
   Earth Engine's EPSG:4326 grid at that scale.
2. The season's layers on both grids, each the mean over the window:
   - `legacy_open`: the scenes from the STAC API with legacy's QA60 mask, read as Earth
     Engine reads them (`ghsci.imagery.legacy_heat`). Every block goes through the shared
     image block store (`CACHING.md`).
   - `legacy_ee`: legacy's expressions on Earth Engine (`ghsci.imagery.heat_ee`).
3. Two files, `cells.tif` and `lattice.tif`, each band then its mask: `ndvi`,
   `ndvi_mask`, `ndbi`, `ndbi_mask`. They are kept (Tier 2, with their `meta.json`) under
   a key of the recipe version (`heat_ee.RECIPE_VERSION` under `legacy_ee`,
   `_hot_season_legacy.OPEN_RECIPE_VERSION` under `legacy_open`), the method, the
   sensor, the CRS, the scale, the window, the scenes, the albedo source and the grids.
4. The sentinel's geometry is the acquisition polygon. Its attributes:

   | Attribute | Holds |
   | --------- | ----- |
   | `path` | `cells.tif` in the loader's per-project durable store |
   | `bands` | the band names, in file order |
   | `grid` | per grid (`cells`, `lattice`), its CRS, origin, resolution and size |
   | `layer_key` | the key the files were built under |
   | `scene_ids` | every scene read, sorted |
   | `size_bytes` | the files' size |
   | `period` | the window, from this run |
   | `method` | the method, from this run |
   | `scenes_found` | how many scenes |
   | `scene_ids_by_collection` | the scene ids per collection, which `urban_heat` reads |

   `details_json` holds the outcome, the method, the window (`hot_season`) and whether the
   files were built or found (`composite_cache`).

## 5. Validation & expectations

`HotSeasonExpectations.expected_min_features = 1`: the sentinel is always written.

## 6. Error conditions

- `heat_season` did not run, or a region ref is absent from the region loader's results
  (`ValueError`).
- `source_selector` called before `resolve_runtime_params` (`ValueError`).
- The STAC search fails (`httpx.HTTPError`), or a scene read fails after its retries
  (`rasterio.errors.RasterioIOError`).
- Earth Engine unavailable or not configured, under `legacy_ee` (`EarthEngineUnavailable`).
- A pinned scene no longer served (`SourcePinUnavailable`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Legacy's NDVI and NDBI, open and Earth Engine, on legacy's grids | Built |
| The layer on the map and on the Data page | Planned (stages 3 and 4 of the design) |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
