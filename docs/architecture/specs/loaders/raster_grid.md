---
loader_class: RasterGridLoader
module: ghsci.loaders.builtins.raster_grid
integration_role: raster_grid
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [region]
produces_feature_types: [grid_cell]
produces_relationship_kinds: [spatial_containment]
produces_observation_keys: []
parameters_model: RasterGridLoaderParams
parameters_fields:
  [attribute_key, band, feature_type_id, fetch, fetch_cache_dir, fetch_country_alpha2, grid_crs, grid_method, grid_size_m, min_intersection_pct, min_value_threshold, nodata, pixel_inclusion, region_record_ref, relationship_region_record_ref, resampling_method, round_value, source_path, unit, validate_as_cog]
expectation_set: RasterGridExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# RasterGridLoader specification

## 1. Purpose

`RasterGridLoader` is the **general-purpose raster → grid loader**: it
vectorises the pixels of any rasterio-readable raster (population, DEM,
NDVI, LST, urban density, …) into `grid_cell` features whose geometry is
the pixel polygon, plus one per-cell observation carrying the pixel value
under a configurable `attribute_key`. Its single responsibility is
turning raster pixels into spatially-aligned analytical cells — cells are
pixels. It is the default population loader. It does not mosaic multiple
tiles, does not do zonal aggregation into non-pixel polygons, and does
not build synthetic grids unrelated to a raster (out of scope — its cells
ARE raster pixels).

## 2. Identity

- **Integration role** — `raster_grid`
- **Provider** — `derived` (reads a raster file on disk; no network fetch)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`
- **Optional upstreams** — none
- **Produces** — feature type `grid_cell`; relationship kind `spatial_containment`; per-cell observations under the configured `attribute_key`

## 3. Configuration parameters

`RasterGridLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `source_path` | `str \| None` | `None` | `source_path` **or** `fetch` | Path to the GeoTIFF (or any rasterio-readable raster). Single file only — multi-tile mosaicking is out of scope. Leave unset and use `fetch` to auto-download (Mode B). |
| `fetch` | `PopulationFetchSpec \| None` | `None` | when no `source_path` | Population auto-fetch intent (Mode B): `provider` (`worldpop`/`ghsl`), `year` (resolver-injected from `target_year`), `variant` (`constrained`/`unconstrained`, WorldPop), `force_refetch`, `timeout_s`. `resolve_runtime_params` downloads the AOI raster and injects `source_path`. |
| `fetch_cache_dir` | `str \| None` | `None` | when `fetch` set | Resolver-injected cache dir (`DeploymentConfig.cache.dir / population`) for downloaded rasters. |
| `fetch_country_alpha2` | `str \| None` | `None` | — | Resolver-injected project ISO 3166-1 alpha-2 country code; WorldPop selects its per-country raster by this. |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for `grid_cell`. |
| `region_record_ref` | `str` | `project_region` | — | `source_record_ref` of the upstream region feature whose polygon clips the raster. |
| `relationship_region_record_ref` | `str \| None` | `None` | — | `source_record_ref` for the per-cell region containment relationship. When `region_record_ref` points at a buffered acquisition polygon, set this to the unbuffered analysis region so downstream reporting can filter results back to it. `None` means "same as `region_record_ref`". |
| `band` | `int` | `1` | — | 1-indexed raster band carrying the value to attribute. |
| `attribute_key` | `str` | `raster_value` | — | Observation `attribute_key` for each pixel value (e.g. `population_total`, `elevation_m`, `ndvi`). |
| `unit` | `str` | `raster_unit` | — | Observation `unit` (e.g. `people`, `metres`, `index_-1_to_1`). |
| `nodata` | `float \| None` | `None` | — | Override the raster's embedded NoData value. `None` honours the raster's own metadata. NoData pixels emit no cell and no observation. |
| `pixel_inclusion` | `Literal["intersect","centroid"]` | `intersect` | — | `intersect`: every pixel touching the region polygon. `centroid`: only pixels whose centroid is inside the region — faster, binary in/out, matches legacy v0's `urban_sample_point_count` convention. |
| `min_intersection_pct` | `float \| None` | `None` | — | Drop pixels whose region-intersection covers less than this fraction (0.0–1.0) of the pixel area. Only meaningful with `pixel_inclusion="intersect"`. Reproduces the legacy `ST_Area(intersection)/ST_Area(pixel) >= 0.1` filter. Regardless of whether the filter is active (and regardless of `grid_method`), every emitted cell records the computed fraction in `attributes_json["area_intersection_pct"]` — centroid inclusion records `1.0` (binary in/out). |
| `min_value_threshold` | `float \| None` | `None` | — | Drop pixels whose value (post-rounding) is below the threshold. Legacy GHS-POP parity: `1.0` (matches `pop_min_threshold: 1`). |
| `round_value` | `bool` | `False` | — | Emit `round(raw)` as the observation value (and the value compared against the threshold). Legacy GHS-POP parity: `True`. |
| `grid_method` | `Literal["raster_pixels","metric_regular","raster_pixels_in_target_crs"]` | `raster_pixels` | — | Grid construction strategy. `raster_pixels`: each pixel is a cell (modern v2). `metric_regular`: regular metric fishnet with area-weighted pixel sums (legacy-leaning). `raster_pixels_in_target_crs`: reproject raster to `grid_crs` first, then vectorise (true legacy v0 mode). |
| `grid_size_m` | `float \| None` | `None` | `grid_method="metric_regular"` | Fishnet cell size in metres. Legacy v0 default 100 m. Ignored by the other methods. |
| `grid_crs` | `str \| None` | `None` | `metric_regular` / `raster_pixels_in_target_crs` | Metric CRS the fishnet is built in / the raster is reprojected into. Should be (near-)equal-area. In `metric_regular` mode falls back to `ProjectConfig.metric_crs` when unset; `raster_pixels_in_target_crs` requires it explicitly. |
| `resampling_method` | `Literal["nearest","average","bilinear","cubic","sum","med","mode"]` | `nearest` | — | `rasterio.warp.Resampling` algorithm used only when `grid_method="raster_pixels_in_target_crs"` reprojects the raster. `average` is closest to legacy for population; `nearest` kept as default for backward-compat. |
| `validate_as_cog` | `bool` | `True` | — | Validate the source is a well-formed Cloud-Optimized GeoTIFF (rio-cogeo `cog_validate`) before reading. Set `False` for casual/dev workflows with non-COG fixtures. |

The `_validate_source_or_fetch` model validator requires at least one of
`source_path` / `fetch` (post-fetch both are set, so it is "at least one",
not "exactly one"). The `_validate_band_and_threshold` model validator
enforces `band >= 1`,
`min_intersection_pct` in `[0.0, 1.0]`, that `min_intersection_pct` is
not combined with `pixel_inclusion="centroid"`, that `metric_regular`
supplies a positive `grid_size_m` and a `grid_crs`, and that
`raster_pixels_in_target_crs` supplies a `grid_crs`.

## 4. Behavior

**Mode A (upload) / Mode B (auto-fetch).** When `source_path` is set the loader
reads that local file (Mode A). When only `fetch` is set, the
`resolve_runtime_params` hook (run by the loader runner after the `region`
upstream resolves and before `source_fingerprint`) derives the AOI bbox from the
**unbuffered** analysis region, downloads the population raster for that AOI via
`_population_fetch.fetch_population_raster` into the fetch cache, and injects the
local clipped path into `source_path` (forcing `validate_as_cog=False`). The rest
of the pipeline — fingerprint (hashes the now-local clip), COG check, `derive` —
is identical to Mode A. WorldPop downloads the whole per-country GeoTIFF once
(the server ignores HTTP Range requests) and windows the AOI locally; both the
country file and the AOI clip are content-addressed in the cache so re-applies
and sibling projects don't re-download.

The single `derive` step:

1. Validate `ctx.params` into `RasterGridLoaderParams` and resolve
   `feature_type_id`.
2. When `validate_as_cog` is set, run `_validate_cog` (rio-cogeo
   `cog_validate`, strict=`False`) so non-COG inputs fail at apply-time.
3. Pick the upstream region by a strict `source_record_ref` match and
   decode its EPSG:4326 WKB polygon.
4. Dispatch on `grid_method`:
   - `metric_regular` → `_emit_metric_regular_grid`: snap a
     `grid_size_m` fishnet over the region in `grid_crs`, read the raster
     window once, and assign each cell an **area-weighted** sum of
     intersecting pixels via an `STRtree` query.
   - `raster_pixels_in_target_crs` → `_emit_reprojected_pixel_grid`:
     reproject the raster into `grid_crs` with the configured
     `resampling_method`, then vectorise each reprojected pixel.
   - `raster_pixels` (default) → `_iterate_pixels`: reproject the region
     into the raster's native CRS once, read only the bounded window,
     and vectorise each pixel.
5. For each surviving pixel/cell, apply the `nodata` skip, optional
   `round_value`, optional `min_value_threshold`, and the
   `pixel_inclusion` / `min_intersection_pct` boundary policy; derive a
   deterministic UUID5 id from a raster-global `(row, col)` record ref
   (`px_*` / `mr_*` / `rt_*`); compute geodesic `area_km2` and the
   cell∩region `area_intersection_pct` (in the mode's working CRS) for
   `attributes_json`; reproject the geometry to EPSG:4326; and emit one
   `grid_cell` `FeatureWrite`, one `ObservationWrite` (with raster-path
   lineage), and one `spatial_containment` `RelationshipWrite` from the
   region to the cell.
6. Return a `CuratedWriteBatch` carrying all cells, observations, and
   relationships.

`source_fingerprint` stream-hashes the raster bytes with SHA-256 so the
runner's ingestion idempotency key tracks content identity — a re-apply
after the file changes at the same path gets a fresh `ingestion_run`
rather than silently rewriting canonical rows under stale lineage.

`external_file_reports` (optional runner hook) reports the raster at
`source_path` for the raw-zone `catalog.file_asset` inventory; the runner
calls it with the post-`resolve_runtime_params` params, so Mode B reports
the downloaded local clip with the fetch intent (provider/year) preserved
in `metadata_json.fetch`. The runner hashes + stats the file and registers
the row at ingest time (see `05_DATA_PIPELINE.md` "Raw-zone inventory").

## 5. Validation & expectations

`RasterGridExpectations` sets `expected_min_features = 1`,
`expected_min_observations = 1`, and `expected_min_relationships = 1` —
at least one cell with one observation, else the run is empty (the region
does not intersect the raster, or a filter is too strict). Because
containment edges are one-per-cell, the relationship floor is redundant
with the feature floor. `suite_failure_threshold` keeps its
`ExpectationSet` default (`0.2`).

## 6. Error conditions

`source_fingerprint` raises `FileNotFoundError` when `source_path` does
not exist (loud-fail rather than reusing a stale ingestion run), `KeyError`
when `params` omits `source_path`, and `ValueError` when `source_path`
points at something that is not a single file. `derive` raises
`ValueError` for: a model-validator rejection (bad `band`,
`min_intersection_pct` range or centroid clash, missing
`grid_size_m`/`grid_crs`); a non-COG input when `validate_as_cog` is on;
a `band` out of range for the actual raster; region bounds that do not
intersect the raster window; or the named `region_record_ref` not found
in the upstream `region` loader's results.

**Mode B (fetch)** error conditions: the model validator rejects params with
neither `source_path` nor `fetch`; `resolve_runtime_params` raises `ValueError`
when `fetch` is set but `fetch_cache_dir` was not injected, or the region
upstream / AOI bbox cannot be resolved; `fetch_population_raster` raises
`ValueError` for a WorldPop fetch without a country code, a WorldPop AOI that
doesn't overlap the country raster, or a GHSL AOI with no land tiles (all
ocean), and `RuntimeError` on a non-404 HTTP error. The resolver additionally
rejects a WorldPop fetch at apply-config time when `project.country` is unset.
In fetch mode `source_fingerprint` hashes the downloaded local clip (which
`resolve_runtime_params` has already injected into `source_path`).

## 7. Legacy parity

`grid_method` is the legacy-parity dial. `raster_pixels` is the modern v2
default (one read pass, cells inherit the raster's native tessellation).
`metric_regular` reproduces legacy v0's 100 m PostGIS fishnet
(`_01_create_study_region.py`) plus the area-weighted population
assignment of `_05_compile_grid.py`. `raster_pixels_in_target_crs` is the
true legacy mode — it mirrors `_04_create_population_grid.py`'s
`gdal.Translate` + `raster2pgsql -t 1x1` + `ST_ConvexHull(rast)` chain by
reprojecting the raster into `grid_crs` before vectorising. For GHS-POP
parity also set `round_value=True` and `min_value_threshold=1.0`
(`pop_est = round(raw)` then drop `< 1`), and `resampling_method="average"`
to remove the dense-tail over-count that `nearest` introduces.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract; Raw zone content-addressing
- [`06_CANONICAL_DATA_MODEL.md`](../../06_CANONICAL_DATA_MODEL.md) — storage CRS invariant; observation rows
- [`19_POPULATION_VERTICAL_SLICE.md`](../../19_POPULATION_VERTICAL_SLICE.md) — the population workflow
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
