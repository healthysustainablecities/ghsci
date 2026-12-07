---
loader_class: RasterGridLoader
module: ghsci.loaders.builtins.raster_grid
integration_role: raster_grid
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: [grid_cell]
produces_relationship_kinds: [spatial_containment]
produces_observation_keys: []
parameters_model: RasterGridLoaderParams
parameters_fields:
  [active_grid_name, analysis_planar_fraction, analysis_region_record_ref, attribute_key, band, dataset_id, exact_cell_bounds, feature_type_id, fetch, fetch_cache_catalog_path, fetch_cache_dir, fetch_cache_enabled, fetch_country_alpha2, fetch_request, fetch_resolved, grid_crs, grid_method, grid_size_m, min_intersection_pct, nodata, nodata_policy, pixel_inclusion, planar_cell_area, region_record_ref, resample_crs, resample_m, round_value, source_path, stac_metadata, threshold, unit, validate_as_cog, value_semantics]
expectation_set: RasterGridExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# RasterGridLoader specification

## 1. Purpose

`RasterGridLoader` is the **general-purpose raster → grid loader**. It has
three explicit representations: native raster pixels, a local metric regular
grid, and an opt-in registered canonical lattice. The canonical Phase-2 path is
population-specific: it accepts certified extensive counts only, allocates by
integer block sum when congruent and coverage-fraction sum otherwise, emits the
complete candidate lattice, and hard-gates persistence on global and 10 km
zone conservation. Density remains deferred because it requires an independently
governed denominator surface.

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
| `fetch_cache_catalog_path` | `str \| None` | `None` | no | Resolver-injected shared Tier-1 artifact-catalog (SQLite) path: Mode-B downloads land as leased, budgeted artifacts via `get_or_build_cached_at` (same discipline as the OSM extract — WorldPop country file + AOI clip as two artifacts; GHSL tiles are discarded staging intermediates of the clip artifact). `None` falls back to the plain filesystem primitive. |
| `fetch_cache_enabled` | `bool` | `True` | no | Resolver-injected mirror of `DeploymentConfig.cache.enabled` for the Mode-B fetch path, which runs before `LoaderContext` exists. |
| `fetch_country_alpha2` | `str \| None` | `None` | — | Resolver-injected project ISO 3166-1 alpha-2 country code; WorldPop selects its per-country raster by this. |
| `fetch_request` | `dict \| None` | `None` | — | Injected by `source_selector_params` for a fetch: the area (`bbox`), country and neighbouring countries it asks for, from the resolved region. It names the source before anything is downloaded (the pin is found from it); the reuse key leaves it out. |
| `fetch_resolved` | `dict \| None` | `None` | — | Injected by `resolve_runtime_params` after a fetch: the product the request resolved to (provider, variant, the vintage actually fetched, release, certified `dataset_id`, projection flag). Provenance records this rather than the request, and the loader identity follows it. |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for `grid_cell`. |
| `region_record_ref` | `str` | `project_region` | — | `source_record_ref` of the upstream region feature whose polygon clips the raster. |
| `analysis_region_record_ref` | `str \| None` | `None` | — | `source_record_ref` of the **unbuffered analysis region** — the polygon that defines what is analytically inside the study area. Everything analytical is measured against it: each cell's `analysis_region_overlap_fraction`, its `spatial_containment` edge, and therefore all regional grouping and population weighting. When `region_record_ref` points at a buffered *acquisition* polygon (the normal case), leave this on `project_region`. `None` means "same as `region_record_ref`" (an unbuffered project). |
| `band` | `int` | `1` | — | 1-indexed raster band carrying the value to attribute. |
| `attribute_key` | `str` | `raster_value` | — | Observation `attribute_key` for each pixel value (e.g. `population_total`, `elevation_m`, `ndvi`). |
| `unit` | `str` | `raster_unit` | — | Observation `unit` (e.g. `people`, `metres`, `index_-1_to_1`). |
| `nodata` | `float \| None` | `None` | — | Override the raster's embedded NoData value. `None` honours the raster's own metadata. What a NoData pixel *means* is `nodata_policy`'s decision, not this field's. |
| `nodata_policy` | `Literal["zero","error","missing"]` | `error` | — | What NoData **means** — a property of the source *product*, not a universal rule. It may mark ocean or outside-model-coverage (no people), or missing/corrupted data (unknown people), and those are not the same claim. `error` (default, safe): a NoData pixel contributing to a cell with positive analysis-region overlap fails ingestion. `zero`: NoData means zero population — valid **only** where the product's documentation says so (cite it in the preset; the three shipped population presets do). `missing`: the cell is emitted with a *null* observation, which makes the regional aggregate raise rather than quietly understate itself. Under `zero` and `missing` the cell is still **emitted, with its containment edge** — silently dropping it is not equivalent to a zero-population cell, since a dropped cell also vanishes from the choropleth, from the region's containment descendants, and from the grid-grain density results. NoData with *no* analysis overlap (the ocean around a coastal city) is never an error and is simply skipped. |
| `pixel_inclusion` | `Literal["intersect","centroid"]` | `intersect` | — | `intersect`: every pixel touching the region polygon. `centroid`: only pixels whose centroid is inside the region — faster, binary in/out. Legacy GHSCI 4.16 keeps every cell that intersects the region (`_04`, `ST_Intersects`), as `intersect` does. |
| `min_intersection_pct` | `float \| None` | `None` | — | Drop pixels whose **acquisition**-region intersection covers less than this fraction (0.0–1.0) of the pixel area. Only meaningful with `pixel_inclusion="intersect"`. This is an *acquisition-side* filter — it decides which pixels are worth vectorising at all — and it is **not** a boundary-weighting rule. Analytical boundary treatment is fractional and automatic (see §4). Do not reach for this expecting the old all-or-nothing 10 % membership test; that test is gone. |
| `threshold` | `Threshold` | `{enabled:false}` | — | Minimum-value filter on the cell's stamped value (the `attribute_key` observation, e.g. `population_total`). Applied in the ingestion **Filter phase** (not during the pixel read), so the grid is built complete then sub-threshold cells are dropped. Off by default. |
| `round_value` | `bool` | `False` | raster pixels only | Emit `round(raw)` as the observation value. Threaded from `population.round_value`; `true` for `aggregation.method: legacy_grid`. Allocated grids reject rounding because rounding before or after fractional allocation breaks conservation. |
| `resample_m` | `float \| None` | `None` | raster pixels only; `value_semantics="count"` | Legacy GHSCI's population grid (`_raster_grid_resample.py`). Before its pixels become cells, the raster is clipped to the acquisition region's bounds in the raster CRS, rounded out to whole source pixels exactly as `gdal.Translate(projWin=…)` does (0.001-pixel tolerance), and resampled with `calculate_default_transform(resolution=)` + `reproject(Resampling.sum)` onto a lattice of this cell size in `resample_crs`, in memory. The total is conserved; GDAL's per-cell weights approximate coverage. The run records the window, lattice and both totals in `details_json.resample`. Threaded from `aggregation.resample_m`. |
| `resample_crs` | `str \| None` | `None` | `resample_m` | Resolver-injected from the project's `metric_crs`. Unset → the analysis region's auto-picked UTM zone, which is the CRS the buffer is built in. |
| `analysis_planar_fraction` | `bool` | `False` | — | Stamp each cell with `analysis_region_planar_fraction`: the share of its planar area, in the CRS the grid is built in (`resample_crs`, `grid_crs`, the canonical grid's CRS), that lies inside the analysis region. Resolver-owned from the methodology (`grid_cell_min_inside`); left out of the dump while `False`. |
| `planar_cell_area` | `bool` | `False` | — | Stamp `area_km2` with the planar area of the lattice cell, in the CRS the grid is built in (`w * h / 10^6` for a `w` by `h` metre cell, legacy's `ST_Area(geom) / 10^6`), instead of the area of its footprint on the ellipsoid. A lattice with no metric cell (a geographic raster's pixels) keeps the geodesic area. Resolver-owned from the methodology (`cell_area`); left out of the dump while `False`. |
| `exact_cell_bounds` | `bool` | `False` | raster pixels only | Stamp each cell with `cell_bounds_m` (`[minx, miny, maxx, maxy]`) and `cell_bounds_crs`: its exact box in the CRS the grid is built in, `c + col * a` and `f + row * e` from the raster's transform, which is what GDAL writes for a pixel. Resampled (the transform is in the resample audit) or native and projected; a fishnet, a canonical lattice, a geographic or a rotated raster get none. Resolver-owned from the methodology (`cell_bounds`); left out of the dump while `False`. |
| `grid_method` | `Literal["raster_pixels","metric_regular","canonical"]` | threaded from `aggregation.method` (`legacy_grid` threads as `raster_pixels` with `resample_m: 100`) | — | Grid construction strategy. The default is `canonical`, a registered lattice (the canonical grid); `legacy_grid` is legacy GHSCI's grid; a `metric_regular` fishnet is independent of the population product. |
| `active_grid_name` | `str \| None` | `None` | canonical | Registry selector — the `g1` Mollweide ladder: `g1_mollweide_100m` / `200m` / `500m` / `1000m` (ADR 0009; `GET /api/v1/catalog/grids` lists them). The loader computes and persists the geometry-only `grid_id`; a registry name is not itself an id. |
| `dataset_id` | `str \| None` | `None` | canonical | Certified product id from a built-in preset, or `custom:<content-sha256>` for an operator declaration. |
| `value_semantics` | `Literal["count","density"] \| None` | `None` | allocated grids | Must be `count` for metric or canonical allocation. It is never inferred from unit, filename, or provider. |
| `grid_size_m` | `float \| None` | `100.0` | `grid_method="metric_regular"` | Fishnet cell size in metres. Cleared by canonical and raster-pixel modes. |
| `grid_crs` | `str \| None` | `None` | — | Projected CRS with metre units on both horizontal axes for the `metric_regular` fishnet. Geographic and foot-based CRSs are rejected because `grid_size_m` is interpreted in metres, and so is one that does not measure the region true to scale (Web Mercator away from the equator; see `metric_crs` in `CONFIGURATION_REFERENCE.md`). Optional — unset → the region's auto-picked local UTM zone (`resolve_metric_crs`). Distinct from `SamplePointLoaderParams.grid_crs` (the storage CRS). |
| `validate_as_cog` | `bool` | `True` | — | Validate the source is a well-formed Cloud-Optimized GeoTIFF (rio-cogeo `cog_validate`) before reading. Set `False` for casual/dev workflows with non-COG fixtures. |
| `stac_metadata` | `dict \| None` | `None` | — | Optional authoritative STAC asset metadata. Canonical mode cross-checks required Projection and Raster extension fields against the opened raster; absence is valid but recorded as a provenance-completeness warning. |

The `_validate_source_or_fetch` model validator requires at least one of
`source_path` / `fetch` (post-fetch both are set, so it is "at least one",
not "exactly one"). The `_validate_band_and_grid` model validator
enforces `band >= 1`,
`min_intersection_pct` in `[0.0, 1.0]`, that `min_intersection_pct` is
not combined with `pixel_inclusion="centroid"`, and that `metric_regular`
supplies a positive `grid_size_m` (`grid_crs` is optional — auto local UTM when unset).
An explicit `grid_crs` must be projected and metre-based; angular and non-metre
coordinate systems fail preflight rather than silently changing the requested scale.
Metric and canonical allocation reject raster-pixel-only inclusion and rounding knobs.

## 4. Behavior

**Mode A (upload) / Mode B (auto-fetch).** When `source_path` is set the loader
reads that local file (Mode A). When only `fetch` is set, the
`resolve_runtime_params` hook (run by the loader runner after the `region`
upstream resolves and before the source is resolved) derives the fetch area from the
region the grid is built over (the buffered acquisition region when there is a
buffer) and from the grid itself, so that every cell touching the region is covered
(`POPULATION_SOURCES.md`, item 5), downloads the population raster for that area via
`_population_fetch.fetch_population_raster` into the fetch cache, and injects the
local clipped path into `source_path` (forcing `validate_as_cog=False`). The rest
of the pipeline — the source part (hashes the now-local clip), COG check, `derive` —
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
   - `raster_pixels` → `iterate_pixels_vectorized`: reproject the region
     into the raster's native CRS once and process its bounded window in full-width,
     block-aligned stripes. With `resample_m`, `resampled_source` first resamples the
     raster in memory and the pixels read are the resampled ones.
   - `metric_regular` → `emit_metric_regular_grid`: snap a
     `grid_size_m` fishnet over the region in `grid_crs` and assign all cells in one
     batched exactextract call through the same fractional allocator used by canonical
     off-frame sources.
   - `canonical` → preflight the AOI and opened raster; enforce any CRS and
     resolution promises carried by the selected built-in dataset certification;
     reject unsupported transforms and semantics; allocate onto the registered
     lattice; perform global and deterministic 10 km-zone conservation; and
     return a run-level allocation manifest.
5. Raster-pixel and metric modes retain the feature-value attribute for filtering;
   only raster-pixel mode supports the explicit v0-compatible rounding option. For
   `canonical`, emit complete grid features without dataset-dependent values in
   feature attributes; population lives in observations, with a minimal
   `allocation_id` lineage reference. Canonical mode rejects thresholding,
   rounding, centroid membership, and minimum-intersection filtering.
6. Project footprints to EPSG:4326 (densified), stamp geodesic `area_km2`, the
   acquisition overlap fraction, the analysis-region area fraction and the
   analysis-region population share, and emit containment only when
   `analysis_region_area_fraction > 0`.
7. Return a `CuratedWriteBatch`. Canonical batches additionally carry an
   `allocation_manifest` in `details_json`; the runner persists it on the
   ingestion run on success and preserves the typed audit diagnostics on
   failure.

### Boundary treatment: fractional, not a threshold

Population is an **extensive** quantity, so a cell straddling the analysis-region
boundary owes the region its *share* of the people, not all of them and not none:

```
analysis_region_area_fraction
    = geodesic_area(cell INTERSECT project_region) / geodesic_area(cell)

analysis_region_overlap_fraction  (the share of the cell's PEOPLE inside)
    = sum(v_p x |p INTERSECT cell INTERSECT project_region| / |p|)
      / sum(v_p x |p INTERSECT cell| / |p|)        over the source pixels p
```

Every cell with any positive area fraction gets a containment edge; downstream,
regional population and every population-weighted regional indicator multiply the
cell's `population_total` by the population share. It is measured on the source
pixels with the estimator that gave the cell its value (exactextract over
`cell INTERSECT project_region`), so it assumes uniformity only inside a source
pixel: the area fraction assumed it across the whole cell, and at a coarse grain or
on a coastline put people where the pixels say there are none (11.9% of Las Palmas
at 1000 m). Where a cell is one source pixel (GHS-POP on the canonical grid's 100 m
level, `raster_pixels` without `resample_m`) the two fractions are the same number and
only the area fraction is computed, and `population_share_basis` is `"area"`. Every
multi-pixel cell gets `population_share_basis = "pixels"` and the share
P(cell ∩ boundary) ÷ P(cell), both measured on the source pixels in one call
(`population_shares`, `pieces_population`); a cell holding no population keeps its
area fraction. A `raster_pixels` run with `resample_m` (the Standard grid,
`legacy_grid`) builds its cells from resampled pixels, so `RasterGridLoader.derive_columnar`
restamps the batch afterwards: it recomputes the share of every cell the boundary cuts
(0 < area fraction < 1, holding people) with `population_shares` against the original
raster, keeps the others' shares, and sets the basis to `"pixels"` on every cell. There
is **no membership threshold**. The
previous rule admitted a cell at ≥10 % overlap and dropped it below, so a cell 9.9 %
inside contributed nothing while one 10.1 % inside contributed its entire population —
a whole cell's people turning on a 0.2 % boundary nudge.

`population_total` itself is never boundary-adjusted: it is the **complete** cell's
population, under both `grid_method`s (the `metric_regular` value is not clipped to any
region). Grid-cell `population_per_sqkm` accordingly stays full-cell population over
full-cell area. Apportioning is the *aggregation's* job, not the cell's.

### The overlap fractions are different things

| Attribute | Measured against | How | What it is for |
| --------- | ---------------- | --- | -------------- |
| `acquisition_region_overlap_fraction` | the **buffered acquisition** polygon (`region_record_ref`) | planar, in the mode's working CRS | a diagnostic: how much of the pixel the vectoriser reached for. With a buffer it is ~1.0 for essentially every cell and carries **no** boundary information. |
| `analysis_region_area_fraction` | the **unbuffered `project_region`** (`analysis_region_record_ref`) | **geodesic** area | membership: the containment edge and all regional grouping. |
| `analysis_region_overlap_fraction` | the **unbuffered `project_region`** | population share, on the source pixels | *the* analytical weight: every regional population total and population-weighted mean. |
| `population_share_basis` | (not a fraction) | `"area"`: the cell is one native source pixel (the canonical grid at a pixel-congruent level, or `raster_pixels` without `resample_m`), so the area fraction is the share (`_raster_grid_core.py`). `"pixels"`: every multi-pixel cell (coarser and off-frame canonical levels, metric_regular, and the resampled restamp in `RasterGridLoader.derive_columnar`), whose share is P(cell ∩ boundary) ÷ P(cell) on the source pixels. | tells `CustomAreasLoader` which cells need the raster opened; `"area"` cells take the area share without it. |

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
extend past the raster; such a cell is unknown (no value), never the partial sum of
its covered part. A buffer cell the raster covers follows `nodata_policy` like any
other: buffer cells enter no regional total, but the neighbourhood densities of the
sample points near the boundary reach them.

The file is the loader's one source part (`source_selector` /
`resolve_source_with_context`): a fetch is keyed by the product and area it asks
for, an upload by its bytes, and the identity is the file's SHA-256, so the
runner's ingestion idempotency key tracks content — a re-apply after the file
changes at the same path gets a fresh `ingestion_run` rather than silently
rewriting canonical rows under stale lineage. The project pins the file: a
refetch that serves other bytes is refused by name (`SourcePinUnavailable`,
dataset `Population`) before it lands in the cache; a new copy reaches a pinned
project only through the update check. The pin is on the derived clip bytes (the
fetch revision is part of the selector), so a library upgrade that changes them
needs "Check for source updates".

`external_file_reports` (optional runner hook) reports the raster at
`source_path` for the raw-zone `catalog.file_asset` inventory; the runner
calls it with the post-`resolve_runtime_params` params, so Mode B reports
the downloaded local clip with the fetch intent (provider/year) preserved
in `metadata_json.fetch`. The runner hashes + stats the file and registers
the row at ingest time (see `05_DATA_PIPELINE.md` "Raw-zone inventory").

The hook also opens the raster and records the STAC-aligned footprint keys
`crs`, `bbox`, `gsd`, and `resolution` on `metadata_json` (see
`05_DATA_PIPELINE.md` "Per-asset metadata (STAC alignment)"), so the Data
page can show where the source covers and in what CRS without re-opening
the file. `bbox` is emitted in EPSG:4326 regardless of the raster's own CRS;
`gsd` is nominal (metres), derived from the centre latitude for a geographic
CRS. The read is best-effort — an unreadable raster still gets its inventory
row, with the footprint keys simply absent.

## 5. Validation & expectations

Canonical mode additionally validates one `grid_id`, unique cell keys,
coverage accounting, estimator-matched global conservation, and per-zone
conservation before returning a batch. Independent Shapely per-cell oracles
remain CI/certification gates because a second exactextract calculation is a
structural reference, not an independent validation of exactextract.

`RasterGridExpectations` sets `expected_min_features = 1`,
`expected_min_observations = 1`, and `expected_min_relationships = 1` —
at least one cell with one observation, else the run is empty (the region
does not intersect the raster, or a filter is too strict).

Containment edges are **not** one-per-cell: a buffered apply emits cells across the
whole acquisition polygon, and only those with positive analysis-region overlap get an
edge. The relationship floor is therefore an independent check — it catches a grid that
was built but landed entirely outside the analysis region.

## 6. Error conditions

`source_selector` raises `FileNotFoundError` when `source_path` does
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
`ValueError` for a WorldPop fetch without a country code (the project country, or
else the one the study area carries), a WorldPop AOI that no national raster reaches, a
GHSL AOI with no land tiles (all ocean) or needing more than 9 tiles, a WorldPop download
that is not a non-empty GeoTIFF in EPSG:4326, and a national raster or GHSL tile that is
not on the shared pixel grid (it is never resampled onto it); a download that does not
return HTTP 200 raises `RuntimeError`. The loader itself raises for a count raster
holding values below zero (an untagged NoData sentinel would be summed) and for a
`raster_pixels` region that extends past the raster. The resolver does not reject a
WorldPop fetch when `project.country` is unset: the study area may carry the country.
In fetch mode the source part hashes the downloaded local clip (which
`resolve_runtime_params` has already injected into `source_path`).

## 7. Choosing a grid strategy

`raster_pixels` — cells inherit the raster's native tessellation in one read pass:
fastest, exact values, no resampling. It ties the cells to the source product, so the
web UI offers it only under `methodology: legacy_v0`. With `resample_m` the cells are
the pixels of the raster resampled the way legacy GHSCI does it, which reproduces
legacy's population grid: on legacy's Las Palmas 2025 example, the same lattice and
the same integer populations on every cell.

`metric_regular` — a project-local regular `grid_size_m` fishnet (in `grid_crs`) with
area-weighted, mass-conserving pixel sums: uniform square cells of a fixed metric
size, comparable across regions and rasters, decoupled from raster resolution. Use
it for analyses that need a consistent footprint within a project. It is **not**
legacy GHSCI's grid: legacy resamples with GDAL's `sum` onto a lattice GDAL anchors at
the clip's corner (`raster_pixels` with `resample_m` reproduces it), where a fishnet is
anchored at the CRS origin, weights by exact coverage and does not round. (Legacy up to
v4.14 used a GDAL-chosen ~104.63 m lattice with nearest-neighbour values, which lost
~8.7 % of the population.)
Metric record references include the normalized CRS/origin/grain grid digest; changing
cell size or CRS therefore mints new identities instead of attaching a new footprint to
an existing row/column ID.

`canonical` — the registered 100 m Mollweide lattice. It uses stable global cell keys,
integer block sums when the source is congruent, and the shared fractional allocator
otherwise. Use it when cells must retain identity across products, vintages, and projects.

## 8. Performance and scaling contract

The three paths deliberately optimize different workloads:

- `raster_pixels` reads block-aligned, full-width stripes capped at roughly one million
  samples. Shapely array operations build and gate pixel boxes; NoData pixels outside the
  analysis region are removed before acquisition-region intersection. On the July 2026
  coastal synthetic benchmark (262,144 pixels read, 16,384 emitted), this pre-gate reduced
  median runtime from 2.334 s to 0.780 s (3.0×) without changing the scalar-oracle bytes.
- Congruent `canonical` sources take an exact integer block-sum path: no reprojection,
  resampling, or coverage overlay.
- `metric_regular` and off-frame `canonical` sources use one batched exactextract call
  with raster-sequential traversal. Spatially adjacent polygons therefore share raster
  block reads. The deterministic zone audit remains a second pass because reusing the
  allocation totals would not be an independent structural check.

COG validation is a data-layout gate, not a promise that every input is fast: Rasterio
reads whole internal blocks for window requests, so tiled sources aligned to the access
pattern remain important. Population downloads are clipped and cached locally before
allocation; remote reads are not mixed into the numerical loop.

The current loader/storage boundary returns three Python object lists and persists them in
one transaction. It is therefore **city-scale, not continental**. A measured 25,921-cell
canonical result retained about 194 MB (~7.5 kB/cell); the safety ceiling is 250,000
candidate cells (roughly 2 GB retained before transient work). Raising that ceiling is not
a scaling strategy. The next architecture for regional/continental operation must stream
Arrow/GeoParquet record batches into staged DuckDB tables, run conservation gates over
staged data, and atomically publish only after the audit succeeds.

## 9. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract; Raw zone content-addressing
- [`06_CANONICAL_DATA_MODEL.md`](../../06_CANONICAL_DATA_MODEL.md) — storage CRS invariant; observation rows
- [`19_POPULATION_VERTICAL_SLICE.md`](../../19_POPULATION_VERTICAL_SLICE.md) — the population workflow
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
