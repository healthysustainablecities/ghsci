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
file; the map and the Data page are to read the same feature (stages 3 and 4 of the
design). The model (a raster an index reads
is a loader of its own, on `NetworkLoader`'s pattern) is the design
`docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`; the shared code is
`ghsci.imagery.layers`.

It has the two profiles of [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md):
`reviewed` and `legacy_ee`, an exact replica of legacy's Earth Engine raster. A project that
names no method gets `legacy_ee` (`green_space.method`); the loader's own parameter, which
the resolver always sets, defaults to `reviewed`.

## 2. Identity

- **Integration role** — `ndvi_year`
- **Provider** — `derived` (reads Sentinel-2 scenes over HTTP during `derive`; no
  download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`
- **Produces** — exactly one feature of type `ndvi_year` (`source_record_ref`
  `ndvi_year`), the layer's sentinel; no relationships, no observations
- **Runs when** — always; the data source is registered with the `custom` role, as the
  other derived chain links, and is not credited (the credit for the imagery is on the
  `greenness` source)
- **Fails how** — optional (`required=False`): a catalogue or image outage fails this
  step, the loaders that read the layer are skipped, the phase succeeds with a warning,
  earlier observations stay current, and the next run tries again

## 3. Configuration parameters

`NdviYearLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets them
from the `green_space` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `ndvi_year` feature type, created by provisioning. |
| `method` | `reviewed` \| `legacy_ee` | `reviewed` | — | The profile that builds the composite. Resolver: `green_space.method`. |
| `metric_crs` | `str` \| `None` | `None` | — | `legacy_ee`: the CRS of the 50 m grid, or the local UTM zone. Resolver: the project's `metric_crs`, passed for `legacy_ee` only. Legacy's lattice needs legacy's `crs_srid` here. |
| `year` | `int` (2017-2100) | — | always | The calendar year of the scenes. Resolver: `green_space.year`, else the project's target year, else (target year not ended) the last complete year. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composite covers. For `reviewed` the resolver passes the buffered region when a buffer is set, so open spaces at the edge are seen; for `legacy_ee` the unbuffered region, as legacy. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | That region's bounds (EPSG:4326), injected by `resolve_runtime_params` for the scene search. Not a setting. |
| `stac_url` | `str` | Earth Search v1 | — | The STAC API serving the scenes. |
| `collection` | `str` | `sentinel-2-c1-l2a` | — | The Sentinel-2 L2A collection (Collection 1: reflectance offset in the asset metadata). |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | Scenes at or above this `eo:cloud_cover` are skipped (legacy's 90). |
| `resolution_m` | `10` \| `20` \| `40` | `40` | — | `reviewed`: composite pixel size. 40 m is the stored average legacy read. Not a setting. |

## 4. Behavior

On every apply, before the reuse key is composed, the loader searches the STAC API for
the year's scenes over the acquisition polygon's bounds below `max_scene_cloud_pct`,
every page, sorted by scene id (`resolve_source_with_context`). The list is the loader's
source: `source_update_mode` does not pin it, and its ids are in the reuse key. So an
identical re-apply writes nothing and reads no pixel, and a new or withdrawn scene runs
`derive` again.

The single `derive` step, reading the items that search found:

1. Read the acquisition polygon from the upstream region loader.
2. No scene: no file. The sentinel is still written, with `path`, `grid`, `layer_key`
   and `size_bytes` null and `reason = "no_scenes"`; `details_json.outcome = "no_scenes"`.
3. Compute the grid and the key (the profile's recipe version, the grid and the scene-id
   list; under `legacy_ee` also the method and the region).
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
   The facts of the build (scenes with clear pixels, scenes without a cloud mask, the
   file's size) are written to a `meta.json` beside the file, a member of the same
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
   | `scenes_with_clear_pixels` | scenes (satellite passes under `reviewed`) that gave a pixel |
   | `scenes_without_cloud_mask` | `legacy_ee`: scenes left out for lack of `MSK_CLASSI` |
   | `size_bytes` | the file's size |
   | `reason` | only when there is no file |

   `details_json` holds the STAC URL, the collection, the year, the recipe version, the
   scenes found, whether the composite was built or found (`composite_cache`) and the
   outcome.

With the cache catalog bound, a rebuilt file lands in a new folder, so `path` changes, the
sentinel is replaced, and the loaders that read the layer run again.

### The `legacy_ee` profile

Step 4 changes; the search, the cache and the sentinel do not.
`ghsci.imagery.legacy_ee` reproduces legacy's `lpugs_analysis` (`global-indicators` branch
`earth-engine` @ `9bdbad12`) as Earth Engine evaluates it, each rule measured in the parity
study:

- **Grid:** 50 m in `metric_crs`, on multiples of 50 m, over the bounds of the region
  simplified by a 50 m Douglas-Peucker (Earth Engine's `simplify(100)` of the planar region).
- **Cloud mask:** bits 10 and 11 of `QA60`, which are bands 1 and 2 of `MSK_CLASSI_B00` in the
  public bucket `gcp-public-data-sentinel-2` (the same product, else the same datatake and
  tile), at 60 m at each output pixel's centre. Scenes sensed from 2022-01-25 to 2024-02-27
  are not masked: `QA60` is empty there, in legacy too. A scene with no `MSK_CLASSI` is left
  out and named in `details_json.scenes_without_cloud_mask`.
- **Values:** the 40 m pyramid level of near infrared and red, taken at each output pixel's
  centre: the mean of each 4 x 4 block of 10 m pixels from the tile's corner, over the
  pixels with a digital number above 0, of reflectance clamped at 0 (`S2_SR_HARMONIZED`).
- **Composite:** NDVI per scene, then the mean of the scenes not masked at each pixel.
- **Extent:** pixels whose centre is inside the exact region.

The tile's cloud limit, the threshold and the year stay settings. Scenes are searched over
the region, not over legacy's 1,600 m buffer: a scene that does not reach the region adds no
pixel. The cache key also holds the method and the region, which the clip depends on.

Years before 2022 are not reproduced: their `QA60` came from GML masks, those scenes have no
`MSK_CLASSI`, so every one is left out, the composite holds no clear pixel, and `GreennessLoader` then
writes no observation (its `outcome = "no_clear_pixel"`). Most of 2022 is missing from `sentinel-2-c1-l2a` under either
profile.

`tests/unit/test_legacy_ee_fixtures.py` holds the grid, the extent, the parks' means and the
green share (the last two are `GreennessLoader`'s) to the seven reference runs in `tests/fixtures/legacy_ee`, and
`tests/integration/test_green_space_replica_live.py` (`GHSCI_NET_TESTS=1`) builds the
composite from the real scenes for Olomouc and Djibouti and requires legacy's LPUGS sets.

## 5. Validation & expectations

`NdviYearExpectations.expected_min_features = 1`: the sentinel is always written, with or
without a file.

## 6. Error conditions

- The acquisition region ref is absent from the upstream region loader's results
  (`ValueError` from `_upstreams.region_polygon`).
- The STAC search fails (`httpx.HTTPError`), which fails the apply before any run opens
  and on an otherwise identical re-apply too, or a scene read fails after its retries
  (`rasterio.errors.RasterioIOError`, `ghsci.imagery.read.READ_RETRY`). Under `legacy_ee`, so
  does a request to the public bucket that fails after its retries (`httpx.HTTPError`).
- A band's file does not declare average copies or holds none at the grid's pixel size,
  or a scene carries no `proj:transform` or `proj:shape` (`ValueError` naming the file or
  the scene; not retried).
- `resolution_m` is not 10, 20 or 40 (`ValidationError`).
- `metric_crs` is not metric or does not cover the region (`resolve_metric_crs`).
- An abort request stops the composite between scenes (`raise_if_aborted`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Reviewed profile: Earth Search C1, SCL mask, 40 m, buffered extent, annual mean | Shipped |
| `legacy_ee` profile (legacy's QA60 mask, 40 m pyramid at 50 m) | Shipped |
| The layer on the map and on the Data page | Planned (stages 3 and 4 of the design) |

Planetary Computer's smaller copies are not averages, so it cannot serve this read. At
40 m a metropolitan grid is a few million pixels, so no block-wise composite is needed
(design of 2026-11-16, `docs/superpowers/specs/2026-11-16-green-index-40m-design.md`).
What it would take to read one layer for green space and urban heat is the method review
[`METHOD_REVIEW_SATELLITE_LAYERS.md`](../../METHOD_REVIEW_SATELLITE_LAYERS.md).

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Sentinel-2 L2A scene classification: ESA, *Sentinel-2 Level-2A Algorithm
  Theoretical Basis Document*
