---
loader_class: NdviYearLoader
module: ghsci.loaders.builtins.ndvi_year
integration_role: ndvi_year
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: [ndvi_year]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: NdviYearLoaderParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, collection, feature_type_id, max_scene_cloud_pct, method, metric_crs, resolution_m, stac_url, year]
expectation_set: NdviYearExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# NdviYearLoader specification

## 1. Purpose

`NdviYearLoader` is a layer loader: it builds the year's Sentinel-2 NDVI composite, keeps
it as a file of the project, and emits one feature that points to it. It writes no
observation. [`GreennessLoader`](greenness.md) names it as an upstream and measures the
file; the map and the Data page read the same feature. The model (a raster an index reads
is a loader of its own, on `NetworkLoader`'s pattern) is the design
`docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`; the shared code is
`ghsci.loaders.builtins._imagery_layers`.

Its `method` chooses who builds the composite: `reviewed`, the open-data profile of
[ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md), built here
from Earth Search; or `legacy_ee` and `legacy_ee_scl`, in which Google Earth Engine
evaluates legacy's own expression on legacy's grid
([ADR 0023](../../../adr/0023-green-index-from-earth-engine.md)). A project that names no
method gets `legacy_ee` (`green_space.method`); the loader's own parameter has no
default, and the resolver always sets it. `derive` picks the route by `method`, in one
place (`_open_data`, `_earth_engine`); the two routes share the cache and the sentinel,
not the build.

## 2. Identity

- **Integration role** — `ndvi_year`
- **Provider** — `derived` (reads Sentinel-2 scenes over HTTP, or asks Earth Engine,
  during `derive`; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`
- **Produces** — exactly one feature of type `ndvi_year` (`source_record_ref`
  `ndvi_year`), the layer's sentinel; no relationships, no observations
- **Runs when** — always; the data source is registered with the `custom` role, as the
  other derived chain links, and is not credited (the credit for the imagery is on the
  `greenness` source)
- **Fails how** — optional (`required=False`): a catalogue or image outage, or under the
  Earth Engine methods no credential or Earth Engine unreachable, fails this step, the loaders that read the layer are skipped, the phase succeeds with a warning,
  earlier observations stay current, and the next run tries again

## 3. Configuration parameters

`NdviYearLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets them
from the `green_space` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `ndvi_year` feature type, created by provisioning. |
| `method` | `reviewed` \| `legacy_ee` \| `legacy_ee_scl` | — | always | Who builds the composite. Resolver: `green_space.method` (default `legacy_ee`). |
| `metric_crs` | `str` \| `None` | `None` | — | The Earth Engine methods: the CRS of the 50 m grid; `None` reads the run's from the region. Resolver: the project's `metric_crs`, passed for them only. Legacy's lattice needs legacy's `crs_srid` here. |
| `year` | `int` (2017-2100) | — | always | The calendar year of the scenes. Resolver: `green_space.year`, else the project's target year, else (target year not ended) the last complete year. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composite covers. For `reviewed` the resolver passes the buffered region when a buffer is set, so open spaces at the edge are seen; for the Earth Engine methods the unbuffered region, as legacy. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | The bounds (EPSG:4326) of the scene search, injected by `resolve_runtime_params`: that region's, or under Earth Engine the region's 1,600 m buffer (legacy's, fixed), over which Earth Engine is asked for both the scene list and the pixels. Not a setting. |
| `stac_url` | `str` | Earth Search v1 | — | `reviewed`: the STAC API serving the scenes. |
| `collection` | `str` | `sentinel-2-c1-l2a` | — | `reviewed`: the Sentinel-2 L2A collection (Collection 1: reflectance offset in the asset metadata). |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | Scenes at or above this scene cloud (`eo:cloud_cover`; Earth Engine `CLOUDY_PIXEL_PERCENTAGE`) are skipped (legacy's 90). |
| `resolution_m` | `10` \| `20` \| `40` | `40` | — | `reviewed`: composite pixel size. 40 m is the stored average legacy read. Not a setting. |

## 4. Behavior

On every apply, before the reuse key is composed, the loader searches for the year's
scenes over `acquisition_bounds` below `max_scene_cloud_pct`, sorted by scene id
(`resolve_source_with_context`): the STAC API, every page, under `reviewed`; Earth Engine's
`PRODUCT_ID`s under the Earth Engine methods. The list is the loader's one source part
(`""`) and the project's pin ([ADR 0024](../../../adr/0024-source-pins.md)): its
selector is the method, the STAC address, the collection, the year, the acquisition bounds
and the cloud cap, so a change of any is a new source and searches afresh. While the pin
stands, an ordinary rerun (`use_available`) does not search: it asks the provider for the
pinned scenes by id (STAC `ids=`; Earth Engine filtered by `PRODUCT_ID`) and, if one is gone,
fails as `source_pin_unavailable` ("Sentinel-2 scenes"). A scene published after the pin
reaches the project only through "Check for source updates", which searches again and moves
the pin if the list changed. The ids are in the reuse key, so an identical re-apply writes
nothing and reads no pixel, and a new or withdrawn scene runs `derive` again.

The single `derive` step, reading what that search found (steps 3 and 4 as `reviewed`
builds; the Earth Engine methods below):

1. Read the acquisition polygon from the upstream region loader.
2. No scene: no file. The sentinel is still written, with `path`, `grid`, `layer_key`
   and `size_bytes` null and `reason = "no_scenes"`; `details_json.outcome = "no_scenes"`.
3. Compute the grid and the key (the profile's recipe version, the grid and the scene-id
   list; under the Earth Engine methods also the method and the region).
4. Build the composite on a grid of `resolution_m` (40 m) covering the acquisition
   polygon, read from the files as Earth Search stores them, with no remote warp
   (`ghsci.imagery.sentinel2.covering_grid`, `index_pass_on_tiles`):
   - **Grid.** In the CRS most scenes carry. A tile's corner is a multiple of 20 m, not
     of 40 m, so the grid sits on the 40 m corner most scenes of that CRS share; a tie
     goes to the smaller offsets, east first.
   - **Read.** Each tile on its own pixels. Near infrared and red are read as the copy
     the file keeps at the grid's pixel size: at 40 m the average of each 4 x 4 block
     of 10 m pixels (the level legacy read), at 20 m of each 2 x 2 block, at 10 m the
     band itself. The scene classification is read on its own 20 m pixels. The file
     must declare its smaller copies averages (`OVR_RESAMPLING_ALG`, or GDAL's
     `OVERVIEW_RESAMPLING`, equal to `AVERAGE`), or the step fails: any other copy is
     another raster.
   - **Onto the grid.** In memory, the mask and the bands by the same pixel
     (`ghsci.imagery.read.pixels_from`): a tile 20 m off the grid gives each grid pixel
     the pixel holding its north-west quarter, and a tile of another UTM zone the pixel
     holding its centre.
   - **Observation.** A pixel is one where every classification pixel under it is
     outside `SCL_EXCLUDED` (0, 1, 3, 8, 9, 10) and both bands are non-zero; NDVI is
     computed from reflectance by each asset's scale and offset and kept within
     [-1, 1]. Scenes of one satellite pass (`s2:datatake_id`) are one observation: where
     their tiles overlap, a pixel comes from the tile that sees most of the grid clear.
   - **Composite.** The mean of every observation
     (`ghsci.imagery.composite.MeanComposite`), with the count per pixel. The
     classification is read first, and a band's block is downloaded only if it holds a
     pixel to use.
5. Keep the composite (Tier 2, with its `meta.json`) under a key of the profile's recipe version, the grid
   and the scene-id list: a re-run reads no scene, and a new or withdrawn scene builds a
   new composite. It is a required artifact of the output manifest, so a reused run
   keeps it from the pruning at the end of the run. Building one reads the blocks of the
   classification and of the bands through the shared image block store (`CACHING.md`),
   each stored level under its own key, so another grid, another project or a
   changed scene list does not download them again. Only a `force_redownload` skips the
   store: a composite the runner repairs reads it, since `force_refresh` alone asks for
   no fresher bytes.
   The facts of the build (scenes with clear pixels, under Earth Engine the request's
   seconds, the file's size) are written to a `meta.json` beside the file, a member of the same
   artifact.
6. Write the sentinel from that `meta.json`, so a run that finds the file writes the
   feature of the run that built it, and storage sees an identical feature. Its geometry
   is the acquisition polygon. Its attributes, all in the form JSON gives back:

   | Attribute | Holds |
   | --------- | ----- |
   | `path` | the GeoTIFF in the loader's per-project durable store |
   | `bands` | `["ndvi", "ndvi_count"]`, in file order |
   | `grid` | `crs`, `west`, `north`, `res`, `width`, `height` |
   | `layer_key` | the key the file was built under |
   | `period` | first day and the day after the last, from this run's `year` |
   | `method` | the profile it was built by |
   | `scene_ids`, `scenes_found` | the scenes searched |
   | `scenes_with_clear_pixels` | satellite passes that gave a pixel (`reviewed`); null under Earth Engine, which does not say |
   | `request_s` | Earth Engine methods: the seconds the request took |
   | `size_bytes` | the file's size |
   | `reason` | only when there is no file |

   `details_json` holds the method, the year, the STAC URL (`reviewed`), the collection,
   the recipe version, the scenes found, whether the composite was built or found (`composite_cache`) and the
   outcome.

With the cache catalog bound, a rebuilt file lands in a new folder, so `path` changes, the
sentinel is replaced, and the loaders that read the layer run again.

### The Earth Engine methods (`legacy_ee`, `legacy_ee_scl`)

Steps 3 and 4 change; the cache and the sentinel do not. `ghsci.imagery.green_ee` asks
Earth Engine to evaluate legacy's `lpugs_analysis` (`global-indicators` branch
`earth-engine` @ `9bdbad12`) for the year, region and grid, in one request, through
`ghsci.imagery.earth_engine_client`, the app's one Earth Engine connection.

- **Collection and filter:** `COPERNICUS/S2_SR_HARMONIZED`, over the bounds of the region's
  1,600 m buffer (legacy's, fixed; `buffer_m` does not apply), 1 January to 1 January,
  `CLOUDY_PIXEL_PERCENTAGE` under `max_scene_cloud_pct`.
- **Cloud mask:** `legacy_ee` masks with bits 10 and 11 of `QA60`, as legacy ran;
  `legacy_ee_scl` with the scene classification outside `ghsci.imagery.scl.SCL_EXCLUDED`.
  `QA60` is empty from 2022-01-25 to 2024-02-27, so `legacy_ee` does not mask clouds in
  imagery from those dates, as legacy did not.
- **Values:** divided by 10000, `normalizedDifference(B8, B4)` per scene, then the mean;
  the second band is the count of clear observations per pixel.
- **Grid:** 50 m in `metric_crs`, on multiples of 50 m, over the bounds of the region
  simplified by a 50 m Douglas-Peucker (Earth Engine's `simplify(100)` of the planar
  region).
- **Extent:** pixels whose centre is outside the exact (unbuffered) region are no data.
- **Source and cache:** the scene ids Earth Engine returns are the source identity. The
  key holds the recipe version (`green_ee.RECIPE_VERSION`, `ee-1`), the method, the region,
  the grid and those ids. An identical re-apply reads nothing; a new or reprocessed scene
  rebuilds.

There is no fallback to `reviewed`: without the server's credential
(`GHSCI_EARTH_ENGINE__PROJECT`, `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE`, section
4.10b of [`CONFIGURATION_REFERENCE.md`](../../CONFIGURATION_REFERENCE.md)) the step fails
and names the missing setting.

`tests/unit/test_legacy_ee_fixtures.py` holds the grid, the extent, the parks' means and the
green share (the last two are `GreennessLoader`'s) to the seven reference runs in
`tests/fixtures/legacy_ee`, on legacy's own raster.
`tests/integration/test_green_space_earth_engine_live.py`, skipped without
`GHSCI_EARTH_ENGINE__PROJECT`, asks Earth Engine for the seven cities on 2025 and requires
legacy's raster and green parks. Run on 2026-12-07: every pixel within 1e-6 of legacy's
raster and the same green parks in all seven, about 30 s a city; `legacy_ee_scl` runs and
differs.

## 5. Validation & expectations

`NdviYearExpectations.expected_min_features = 1`: the sentinel is always written, with or
without a file.

## 6. Error conditions

- The acquisition region ref is absent from the upstream region loader's results
  (`ValueError` from `_upstreams.region_polygon`).
- The STAC search fails (`httpx.HTTPError`), which fails the apply before any run opens
  and on an otherwise identical re-apply too, or a scene read fails after its retries
  (`rasterio.errors.RasterioIOError`, `ghsci.imagery.read.READ_RETRY`).
- Under the Earth Engine methods, the scene list and the raster are Earth Engine requests:
  with no credential, a key file that does not exist, Earth Engine unreachable or a
  request refused after its retries (quota, too large, timeout), the step fails with
  `EarthEngineUnavailable` naming the cause (`ghsci.imagery.earth_engine_client`).
- A band's file does not declare average copies or holds none at the grid's pixel size,
  or a scene carries no `proj:transform` or `proj:shape` (`ValueError` naming the file or
  the scene; not retried).
- `resolution_m` is not 10, 20 or 40 (`ValidationError`).
- The region carries no `metric_crs` and none is configured (`_upstreams.run_metric_crs`).
- An abort request stops the composite between scenes (`raise_if_aborted`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Reviewed profile: Earth Search C1, SCL mask, 40 m, buffered extent, annual mean | Shipped |
| `legacy_ee` and `legacy_ee_scl` (Earth Engine, legacy's expression on legacy's 50 m grid; `legacy_ee` the default) | Shipped |
| The layer on the map and on the Data page | Shipped |

Most of 2022 is missing from `sentinel-2-c1-l2a`, so `reviewed` sees few scenes that
year. Planetary Computer's smaller copies are not averages, so it cannot serve this read. At
40 m a metropolitan grid is a few million pixels, so no block-wise composite is needed
(design of 2026-11-16, `docs/superpowers/specs/2026-11-16-green-index-40m-design.md`).
What it would take to read one layer for green space and urban heat is the method review
[`METHOD_REVIEW_SATELLITE_LAYERS.md`](../../METHOD_REVIEW_SATELLITE_LAYERS.md).

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [ADR 0023](../../../adr/0023-green-index-from-earth-engine.md) — the Earth Engine methods
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Sentinel-2 L2A scene classification: ESA, *Sentinel-2 Level-2A Algorithm
  Theoretical Basis Document*
