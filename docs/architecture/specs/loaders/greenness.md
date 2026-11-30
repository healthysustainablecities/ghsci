---
loader_class: GreennessLoader
module: ghsci.loaders.builtins.greenness
integration_role: greenness
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [open_space, raster_grid, region]
optional_upstream_loaders: [custom_areas]
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: [green_share, ndvi_green, ndvi_mean, ndvi_valid_share]
parameters_model: GreennessLoaderParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, collection, max_scene_cloud_pct, method, metric_crs, ndvi_threshold, region_record_ref, resolution_m, stac_url, year]
expectation_set: GreennessExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# GreennessLoader specification

## 1. Purpose

`GreennessLoader` builds the annual Sentinel-2 NDVI composite behind the green-space
family (large public urban green space, LPUGS) and writes it as observations on
features other loaders already made: the open spaces, the grid cells, the region and
the custom areas.
It has the two profiles of [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md):
`reviewed` (the default; open data, no Google) and two Earth Engine profiles, `legacy_ee` and `legacy_ee_scl`, in which
Earth Engine evaluates legacy's own expression ([ADR 0022](../../../adr/0022-green-index-from-earth-engine.md)).

## 2. Identity

- **Integration role** — `greenness`
- **Provider** — `derived` (reads Sentinel-2 scenes over HTTP during `derive`; no
  download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `raster_grid`, `open_space`
- **Optional upstreams** — `custom_areas`: its areas are measured with the region, in
  the same zonal call (ADR 0021). A successful run without it (no area file, or that
  loader failed) writes nothing on the areas, so areas still current keep their last
  `green_share`; a year with nothing found retires every `green_share`, the areas'
  included (section 5); areas removed from the configuration are retired with their
  observations by provisioning
- **Produces** — no features or relationships; observations `ndvi_mean`,
  `ndvi_valid_share`, `ndvi_green` (open spaces; 1 when `ndvi_mean` ≥ `ndvi_threshold`, the
  LPUGS test, else 0), `ndvi_mean`, `green_share` (grid cells) and
  `green_share` (the region and each custom area)
- **Runs when** — always; the data source is registered with the `custom` role, as the
  other derived chain links
- **Fails how** — optional (`required=False`): a catalogue or image outage fails this
  step only. The phase succeeds with a warning, earlier observations stay current, and
  the next run tries again

## 3. Configuration parameters

`GreennessLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets
them from the `green_space` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `method` | `reviewed` \| `legacy_ee` \| `legacy_ee_scl` | `reviewed` | — | The profile that builds the composite. Resolver: `green_space.method`. |
| `metric_crs` | `str` \| `None` | `None` | — | The two Earth Engine profiles: the CRS of the 50 m grid, or the local UTM zone. Resolver: the project's `metric_crs`, passed for them only. Legacy's lattice needs legacy's `crs_srid` here. |
| `year` | `int` (2017-2100) | — | always | The calendar year of the scenes. Resolver: `green_space.year`, else the project's target year, else (target year not ended) the last complete year. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region, whose `green_share` is written. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the composite covers. For `reviewed` the resolver passes the buffered region when a buffer is set, so open spaces at the edge are seen; for the two Earth Engine profiles the unbuffered region, as legacy. |
| `acquisition_bounds` | 4 `float`s \| `None` | `None` | — | That region's bounds (EPSG:4326), injected by `resolve_runtime_params` for the scene search. Not a setting. |
| `stac_url` | `str` | Earth Search v1 | — | The STAC API serving the scenes. |
| `collection` | `str` | `sentinel-2-c1-l2a` | — | The Sentinel-2 L2A collection (Collection 1: reflectance offset in the asset metadata). |
| `max_scene_cloud_pct` | `float` (0-100) | `90` | — | Scenes at or above this `eo:cloud_cover` are skipped (legacy's 90). |
| `ndvi_threshold` | `float` (-1-1) | `0.2` | — | NDVI at or above which a pixel is green (published 0.2). |
| `resolution_m` | `10` \| `20` \| `40` | `40` | — | `reviewed`: composite pixel size. 40 m is the stored average legacy read. Not a setting. |

## 4. Behavior

This section describes `reviewed`; the Earth Engine profiles follow it.

On every apply, before the reuse key is composed, the loader searches the STAC API for
the year's scenes over the acquisition polygon's bounds below `max_scene_cloud_pct`,
every page, sorted by scene id (`resolve_source_with_context`). The list is the loader's
source: `source_update_mode` does not pin it, and its ids are in the reuse key. So an
identical re-apply writes nothing and reads no pixel, and a new or withdrawn scene runs
`derive` again. The output manifest digests the observations, resolving the types of the
features they sit on from the store, so a store that moved (green space off, then on)
also runs `derive` again.

The single `derive` step, reading the items that search found:

1. Read the region feature (`region_record_ref`) and the acquisition polygon from
   the upstream region loader.
2. No scene: write no observation, retire what an earlier run wrote (section 5),
   `details_json.outcome = "no_scenes"`.
3. Build the composite on a grid of `resolution_m` (40 m) covering the acquisition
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
4. Cache the composite (Tier 2) under a key of the profile's recipe version, the grid
   and the scene-id list: a re-run reads no scene, and a new or withdrawn scene builds a
   new composite. It is a required artifact of the output manifest, so a reused run
   keeps it from the pruning at the end of the run. Building one reads the blocks of the
   classification and of the bands through the shared image block store (`CACHING.md`),
   each stored level under its own key, so another grid, another project or a
   changed scene list does not download them again. Only a `force_redownload` skips the
   store: a composite the runner repairs reads it, since `force_refresh` alone asks for
   no fresher bytes.
5. Zonal statistics (exactextract, coverage-weighted, the geometries reprojected
   into the composite's CRS): per geometry the mean NDVI over valid pixels, the
   valid share of its area, and the share of its valid pixels at or above
   `ndvi_threshold`. No valid pixel on any open space, cell or the region (the
   custom areas never decide it): no observation, retire what an earlier run wrote
   (section 5), `outcome = "no_clear_pixel"`.
6. Write the observations (a geometry with no valid pixel gets `quality_flag="null"`),
   with `details_json`: the STAC URL, collection, year, CRS, resolution, scene ids,
   `scenes_with_clear_pixels` (satellite passes under `reviewed`), the median clear
   observations per pixel, the cache outcome and the outcome.

### The Earth Engine profiles (`legacy_ee`, `legacy_ee_scl`)

Steps 2 to 5 change; the observations do not. [ADR 0022](../../../adr/0022-green-index-from-earth-engine.md)
replaces the open-data imitation of Earth Engine with Earth Engine itself. `ghsci.imagery.green_ee` asks it to evaluate
legacy's `lpugs_analysis` (`global-indicators` branch `earth-engine` @ `9bdbad12`) for the project's year, region and
grid, through `ghsci.imagery.earth_engine_client`, the app's one Earth Engine connection.

- **Collection and filter:** `COPERNICUS/S2_SR_HARMONIZED`, over the bounds of the region's 1,600 m buffer (legacy's,
  fixed; `buffer_m` does not apply), 1 January to 1 January, `CLOUDY_PIXEL_PERCENTAGE` under `max_scene_cloud_pct`.
- **Cloud mask:** `legacy_ee` masks with bits 10 and 11 of `QA60`, as legacy ran; `legacy_ee_scl` with the scene
  classification outside `ghsci.imagery.scl.SCL_EXCLUDED`. `QA60` is empty from 2022-01-25 to 2024-02-27, so
  `legacy_ee` does not mask clouds in imagery from those years.
- **Values:** divided by 10000, `normalizedDifference(B8, B4)` per scene, then the mean.
- **Grid:** 50 m in `metric_crs`, on multiples of 50 m, over the bounds of the region simplified by 50 m. Pixels whose
  centre is outside the exact region are no data.
- **Bands returned:** the NDVI mean, and the count of clear observations per pixel.
- **Zonal statistics:** over the pixels whose centre is inside the geometry, unweighted (`green_ee.centre_means`).
- **Source and cache:** on every apply Earth Engine is asked for the filtered collection's scene ids; they are the
  source identity. The composite is cached by recipe version (`ee-1`), method, region, grid and those ids. An identical
  re-apply reads nothing; a new or reprocessed scene rebuilds.
- **Details:** `details_json` holds the method, collection, year, recipe version, scene count and ids, and the request
  time.

`GreennessLoader.derive` picks this route or the open-data one by `method`, in one place. The two routes share no
module. The setting `green_space.year`, `ndvi_threshold` and `max_scene_cloud_pct` apply to all three methods;
`resolution_m` and the buffered acquisition region apply to `reviewed` only.

`tests/unit/test_legacy_ee_fixtures.py` holds the grid, the extent, the parks' means and the green share to the seven
reference runs in `tests/fixtures/legacy_ee`. `tests/integration/test_green_space_earth_engine_live.py` is skipped
without `GHSCI_EARTH_ENGINE__PROJECT`; it asks Earth Engine for each of the seven cities on 2025 and checks the raster
against `*_lpugs_ndvi50.tif` and the green parks against legacy's. It has not been run yet.

## 5. Validation & expectations

`GreennessExpectations.expected_min_observations = 0`: a year with no clear scene
writes none, and the indicators that need them are then not scheduled.

Such a run's batch is empty, but it sits on features other loaders keep, so it would
replace nothing and leave another year's rows current. It names every scope it wrote
in `retired_observation_scopes` instead: the apply retires those keys (by attribute
key, so every `green_share` goes, the custom areas' included, whether or not
`custom_areas` ran), moving their
generations, and the output manifest digests the emptied scopes. So an identical
re-apply writes nothing, and a return to that year after a good one retires them again.

## 6. Error conditions

- The region refs are absent from the upstream region loader's results (`ValueError`
  from `_upstreams.region_feature`).
- The STAC search fails (`httpx.HTTPError`), which fails the apply before any run opens
  and on an otherwise identical re-apply too, or a scene read fails after its retries
  (`rasterio.errors.RasterioIOError`, `ghsci.imagery.read.READ_RETRY`). Under the two Earth Engine
  profiles, the search and the read are one Earth Engine request: with no credential
  (`GHSCI_EARTH_ENGINE__PROJECT`, `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE`), Earth Engine unreachable or a request
  refused (quota, too large, timeout), the step fails naming the cause. There is no fallback to `reviewed`.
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
| `legacy_ee` and `legacy_ee_scl` profiles (Earth Engine, legacy's expression on legacy's 50 m grid) | Shipped; live test not yet run |
| Default `legacy_ee`, and every project's draft moved to it (ADR 0022 step 2) | Planned; owner-decided, separate change |
| LPUGS access indicators (destination `large_public_green_space`, reading `ndvi_green`) | Shipped |

Planetary Computer's smaller copies are not averages, so it cannot serve this read. At
40 m a metropolitan grid is a few million pixels, so no block-wise composite is needed
(design of 2026-11-16, `docs/superpowers/specs/2026-11-16-green-index-40m-design.md`).

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Sentinel-2 L2A scene classification: ESA, *Sentinel-2 Level-2A Algorithm
  Theoretical Basis Document*
