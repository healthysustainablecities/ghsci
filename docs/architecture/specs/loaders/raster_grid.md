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
  [analysis_region_record_ref, attribute_key, band, feature_type_id, fetch, fetch_cache_dir, fetch_country_alpha2, grid_crs, grid_method, grid_size_m, min_intersection_pct, nodata, nodata_policy, pixel_inclusion, region_record_ref, round_value, source_path, threshold, unit, validate_as_cog]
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
| `analysis_region_record_ref` | `str \| None` | `None` | — | `source_record_ref` of the **unbuffered analysis region** — the polygon that defines what is analytically inside the study area. Everything analytical is measured against it: each cell's `analysis_region_overlap_fraction`, its `spatial_containment` edge, and therefore all regional grouping and population weighting. When `region_record_ref` points at a buffered *acquisition* polygon (the normal case), leave this on `project_region`. `None` means "same as `region_record_ref`" (an unbuffered project). |
| `band` | `int` | `1` | — | 1-indexed raster band carrying the value to attribute. |
| `attribute_key` | `str` | `raster_value` | — | Observation `attribute_key` for each pixel value (e.g. `population_total`, `elevation_m`, `ndvi`). |
| `unit` | `str` | `raster_unit` | — | Observation `unit` (e.g. `people`, `metres`, `index_-1_to_1`). |
| `nodata` | `float \| None` | `None` | — | Override the raster's embedded NoData value. `None` honours the raster's own metadata. What a NoData pixel *means* is `nodata_policy`'s decision, not this field's. |
| `nodata_policy` | `Literal["zero","error","missing"]` | `error` | — | What NoData **means** — a property of the source *product*, not a universal rule. It may mark ocean or outside-model-coverage (no people), or missing/corrupted data (unknown people), and those are not the same claim. `error` (default, safe): a NoData pixel contributing to a cell with positive analysis-region overlap fails ingestion. `zero`: NoData means zero population — valid **only** where the product's documentation says so (cite it in the preset; the three shipped population presets do). `missing`: the cell is emitted with a *null* observation, which makes the regional aggregate raise rather than quietly understate itself. Under `zero` and `missing` the cell is still **emitted, with its containment edge** — silently dropping it is not equivalent to a zero-population cell, since a dropped cell also vanishes from the choropleth, from the region's containment descendants, and from the grid-grain density results. NoData with *no* analysis overlap (the ocean around a coastal city) is never an error and is simply skipped. |
| `pixel_inclusion` | `Literal["intersect","centroid"]` | `intersect` | — | `intersect`: every pixel touching the region polygon. `centroid`: only pixels whose centroid is inside the region — faster, binary in/out, matches legacy v0's `urban_sample_point_count` convention. |
| `min_intersection_pct` | `float \| None` | `None` | — | Drop pixels whose **acquisition**-region intersection covers less than this fraction (0.0–1.0) of the pixel area. Only meaningful with `pixel_inclusion="intersect"`. This is an *acquisition-side* filter — it decides which pixels are worth vectorising at all — and it is **not** a boundary-weighting rule. Analytical boundary treatment is fractional and automatic (see §4). Do not reach for this expecting the old all-or-nothing 10 % membership test; that test is gone. |
| `threshold` | `Threshold` | `{enabled:false}` | — | Minimum-value filter on the cell's stamped value (the `attribute_key` observation, e.g. `population_total`). Applied in the ingestion **Filter phase** (not during the pixel read), so the grid is built complete then sub-threshold cells are dropped. Off by default. |
| `round_value` | `bool` | `False` | — | Emit `round(raw)` as the observation value (whole-person counts). |
| `grid_method` | `Literal["raster_pixels","metric_regular"]` | `raster_pixels` | — | Grid construction strategy. `raster_pixels` (default): each pixel is a cell — native, fast, lossless. `metric_regular`: a regular `grid_size_m` metric fishnet with area-weighted pixel sums — a uniform, mass-conserving analysis grid decoupled from raster resolution. |
| `grid_size_m` | `float \| None` | `None` | `grid_method="metric_regular"` | Fishnet cell size in metres (common default 100 m). Ignored by `raster_pixels`. |
| `grid_crs` | `str \| None` | `None` | — | Metric (near-equal-area) CRS the `metric_regular` fishnet is built in. Optional — unset → the region's auto-picked local UTM zone (`resolve_metric_crs`). Distinct from `SamplePointLoaderParams.grid_crs` (the storage CRS). |
| `validate_as_cog` | `bool` | `True` | — | Validate the source is a well-formed Cloud-Optimized GeoTIFF (rio-cogeo `cog_validate`) before reading. Set `False` for casual/dev workflows with non-COG fixtures. |

The `_validate_source_or_fetch` model validator requires at least one of
`source_path` / `fetch` (post-fetch both are set, so it is "at least one",
not "exactly one"). The `_validate_band_and_grid` model validator
enforces `band >= 1`,
`min_intersection_pct` in `[0.0, 1.0]`, that `min_intersection_pct` is
not combined with `pixel_inclusion="centroid"`, that `metric_regular`
supplies a positive `grid_size_m` (`grid_crs` is optional — auto local UTM when unset).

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
   - `raster_pixels` (default) → `iterate_pixels`: reproject the region
     into the raster's native CRS once, read only the bounded window,
     and vectorise each pixel.
   - `metric_regular` → `emit_metric_regular_grid`: snap a
     `grid_size_m` fishnet over the region in `grid_crs`, read the raster
     window once, and assign each cell an **area-weighted** sum of
     intersecting pixels via an `STRtree` query.
5. For each pixel/cell: resolve NoData per `nodata_policy`; apply optional
   `round_value` and the acquisition-side `pixel_inclusion` /
   `min_intersection_pct` policy; stamp the value on
   `attributes_json[attribute_key]` (so the Filter phase can threshold on
   it); derive a deterministic UUID5 id from the record ref (`px_{row}_{col}`
   raster-global, or `mr_{row}_{col}` off the fixed `(0, 0)` lattice origin
   of `grid_crs`); project the footprint to EPSG:4326, **densified** (see
   below); stamp geodesic `area_km2` plus the **two** overlap fractions; and
   emit one `grid_cell` `FeatureWrite`, one `ObservationWrite` (with
   raster-path + `nodata_policy` lineage), and — **if and only if
   `analysis_region_overlap_fraction > 0`** — one `spatial_containment`
   `RelationshipWrite` from the analysis region to the cell.
6. Return a `CuratedWriteBatch` carrying all cells, observations, and
   relationships.

### Boundary treatment: fractional, not a threshold

Population is an **extensive** quantity, so a cell straddling the analysis-region
boundary owes the region its *share* of the people, not all of them and not none:

```
analysis_region_overlap_fraction
    = geodesic_area(cell INTERSECT project_region) / geodesic_area(cell)
```

Every cell with any positive overlap gets a containment edge; downstream, regional
population and every population-weighted regional indicator multiply the cell's
`population_total` by this fraction. There is **no membership threshold**. The
previous rule admitted a cell at ≥10 % overlap and dropped it below, so a cell 9.9 %
inside contributed nothing while one 10.1 % inside contributed its entire population —
a whole cell's people turning on a 0.2 % boundary nudge.

`population_total` itself is never boundary-adjusted: it is the **complete** cell's
population, under both `grid_method`s (the `metric_regular` value is not clipped to any
region). Grid-cell `population_per_sqkm` accordingly stays full-cell population over
full-cell area. Apportioning is the *aggregation's* job, not the cell's.

### The two overlap fractions are different things

| Attribute | Measured against | How | What it is for |
| --------- | ---------------- | --- | -------------- |
| `acquisition_region_overlap_fraction` | the **buffered acquisition** polygon (`region_record_ref`) | planar, in the mode's working CRS | a diagnostic: how much of the pixel the vectoriser reached for. With a buffer it is ~1.0 for essentially every cell and carries **no** boundary information. |
| `analysis_region_overlap_fraction` | the **unbuffered `project_region`** (`analysis_region_record_ref`) | **geodesic** | *the* analytical quantity — the containment edge, all regional grouping, all population weighting. |

The old `area_intersection_pct` was the former under a name that sounded like the
latter. It is removed outright, not aliased.

### Densified footprints

A pixel is a rectangle in the **raster's** CRS (Mollweide for GHS-POP) and a fishnet
cell is a square in `grid_crs` (a local UTM) — but in EPSG:4326 their edges **curve**.
Transforming only the four corners therefore measures a slightly different polygon than
the cell actually is. `densify_segment_length_m` measures how finely the edges must be
subdivided for the transformed cell's geodesic area to converge (relative tolerance
`1e-7`), decides it **once per raster**, and `to_4326_densified` applies it. For a 100 m
cell under any sane projection — and for every geographic source — the corners already
converge and nothing is subdivided, so the common case costs nothing.

The densified polygon is the cell's **footprint of record**: it is what is stored as
`geometry_wkb_hex`, what `area_km2` measures, and what the overlap fraction intersects.
Stored polygon, stored area and stored fraction therefore all describe one shape.
Geodesic areas here are a **bounded approximation, not exact**, and the bound is the
convergence criterion above.

### Raster coverage is an error, never a short count

The read window is derived from the complete candidate-cell extent (not the region's),
clamped to the raster, so every pixel that can contribute to a candidate cell is read.
A cell with `analysis_region_overlap_fraction > 0` that is **not fully inside the
raster's valid extent fails ingestion** — the population product does not cover the
study area, and counting the missing part as zero people would understate the region
silently. (A `quality_flag` would not help: every consumer that did not explicitly
filter on it would still sum the short count.) Cells with zero analysis overlap may
extend past the raster; they contribute nothing analytically.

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
does not intersect the raster, or a filter is too strict).

Containment edges are **not** one-per-cell: a buffered apply emits cells across the
whole acquisition polygon, and only those with positive analysis-region overlap get an
edge. The relationship floor is therefore an independent check — it catches a grid that
was built but landed entirely outside the analysis region. `suite_failure_threshold`
keeps its `ExpectationSet` default (`0.2`).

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

## 7. Choosing a grid strategy

`raster_pixels` (default) — cells inherit the raster's native tessellation in one
read pass: fastest, exact values, no resampling. Use it unless you specifically
need uniform metric cells.

`metric_regular` — a regular `grid_size_m` fishnet (in `grid_crs`) with
area-weighted, mass-conserving pixel sums: uniform square cells of a fixed metric
size, comparable across regions and rasters, decoupled from raster resolution. Use
it for analyses that need a consistent cell footprint. (This is also the shape of
the legacy GHSCI v0 100 m grid + area-weighted assignment.)

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract; Raw zone content-addressing
- [`06_CANONICAL_DATA_MODEL.md`](../../06_CANONICAL_DATA_MODEL.md) — storage CRS invariant; observation rows
- [`19_POPULATION_VERTICAL_SLICE.md`](../../19_POPULATION_VERTICAL_SLICE.md) — the population workflow
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
