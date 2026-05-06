# M7 — Real GHS-POP Raster Ingestion

**Goal.** Replace the M5 placeholder CSV-backed `GhsPopLoader` with the architecture-specified raster pipeline: rasterio + rio-cogeo + exactextract. The loader contract (`@source_loader`, `fetch_raw`/`standardize`/`to_curated`) does not change; the implementations of `standardize` and `to_curated` swap.

**Inputs.**
- Concept inventory: `M7_LEGACY_AUDIT.md`.
- Architecture contracts: `05_DATA_PIPELINE.md` (Standardized `raster_v1`, large-raster reading pattern), `19_POPULATION_VERTICAL_SLICE.md` (claim 3: `population_total` is the canonical observation; claim 11: reprojection policy).
- Current placeholder: `src/ghsci/loaders/builtins/population.py` (CSV path; declares `standardized_contract="raster_v1"` already).

**Out of scope for M7.**
- HTTP fetch with ETag/Last-Modified caching (deferred — local file path only).
- Multi-version provider routing (R2019, R2022A, R2023A, R2025A as separate fetch flows). v1 ingests whatever the operator-supplied path points at; release-version-aware fetch is a v1.x slice.
- Density computation (`pop_per_sqkm`). The legacy carries this as a column on the population_grid table; v2 leaves it to the indicator layer per `19_POPULATION_VERTICAL_SLICE.md` claim 3 (observation = raw `population_total`).

## Slice plan

Each slice ships with tier 1+2+3 tests in the same PR per `15_TESTING.md`. Tier 4+5 land at slice boundaries where they make sense (slice 1 e2e, slice 4 perf).

### Slice 1 — Toolchain + minimal raster path
**Scope:** wire rasterio + rio-cogeo + exactextract; replace `standardize` and `to_curated` for the single-tile case.

- Add `rasterio>=1.3`, `rio-cogeo>=5`, `exactextract>=0.2` to `pyproject.toml`. Confirm pre-existing pins in the unprune list are kept.
- `GhsPopLoaderParams`:
  - Add `format: Literal["csv", "raster"] = "raster"` (default flips to raster).
  - Drop the "csv only" validator; both formats supported.
  - Add `source_crs: str | None = None` — operator hint when the raster's embedded CRS is missing (rare; default trusts the file).
  - Add `raster_band: int = 1`, `raster_nodata: float | None = None` — per legacy convention.
- `GhsPopLoader.source_fingerprint`: file sha256 already correct for raster (binary read).
- `fetch_raw`: read whatever file is at `source_path` (CSV or raster); copy to Raw zone unchanged. The format discrimination happens downstream in `standardize`.
- `standardize` (raster branch): use rio-cogeo to convert the input GeoTIFF to a COG; record `crs`, `band_count`, `nodata`, `width`, `height` in `metadata_json`. CSV branch unchanged.
- `to_curated` (raster branch): open the COG with rasterio; for each upstream `grid_cell` feature, run exactextract `sum` zonal stats; emit one `ObservationWrite` per cell with `attribute_key="population_total"`, `unit="people"`, `value_numeric=<sum>`.

**Acceptance:**
- Tier 2 unit: `standardize` produces a valid COG (rio-cogeo's `cog_validate` passes).
- Tier 2 unit: `to_curated` zonal stats match a known-good fixture (synthesize a 4×4 raster + 4 cells, assert per-cell sums).
- Tier 3 contract: `GhsPopLoader` ingests a fixture raster end-to-end against the memory backend; the produced observations land on the canonical grid_cell features.
- Tier 5 e2e: `tests/e2e/test_population_apply.py::test_apply_succeeds_with_real_raster_format` (currently skipped pending M7).

### Slice 2 — Multi-tile mosaic
**Scope:** legacy ships GHS-POP as a tile set; v2 must accept either a single file OR a directory of tiles and produce a single mosaicked COG at the Standardize step.

- `GhsPopLoaderParams`: allow `source_path` to point at a directory; if so, list `*.tif`/`*.tiff` files inside.
- `standardize`: when `source_path` is a directory, use `rasterio.merge.merge` or `gdal.BuildVRT` → COG export to produce a single mosaicked COG. Single-file path unchanged.

**Acceptance:**
- Tier 2 unit: 2-tile horizontal mosaic produces a COG whose extent and pixel values match concatenation.
- Tier 3 contract: mosaic-input + grid_cells path produces the same observations as if the tiles were pre-merged externally.

### Slice 3 — CRS handling + NoData policy
**Scope:** make the reprojection-happens-at-zonal-stats invariant explicit.

- `standardize`: keep raster in source CRS (per `19_POPULATION_VERTICAL_SLICE.md` claim 11); record CRS in `metadata_json.crs` (e.g. `"ESRI:54009"` for GHS-POP).
- `to_curated`: when grid_cells are in a different CRS than the raster (always true for Mollweide GHS-POP), let exactextract handle the reprojection of cell geometries to the raster CRS for the overlay (or reproject the cells once before the loop). DO NOT reproject the raster.
- NoData policy: cells whose intersected pixels are ALL nodata produce NO observation row (not a zero-valued one). Cells with mixed nodata/valid pixels sum the valid pixels only — exactextract handles this natively.
- `GhsPopExpectations`: add `expected_source_crs: str | None = None` as a soft expectation; if set and the raster's CRS differs, route to quarantine per the validation gate behavior in `19_POPULATION_VERTICAL_SLICE.md`.

**Acceptance:**
- Tier 2 unit: synthetic raster in EPSG:32633 + grid in EPSG:4326 produces correct sums (proves the cell-side reprojection works).
- Tier 2 unit: nodata-only cell → no observation row; mixed cell → sum of valid pixels.
- Tier 4 integration: corrupt-CRS fixture routes to `catalog.ingestion_quarantine` per claim 11.

### Slice 4 — Robustness + performance baseline
**Scope:** carry the legacy's sanity gates and establish a perf baseline so we can detect regression in M9+.

- `GhsPopExpectations`:
  - `expected_min_observations: int = 1` (already present, kept).
  - `expected_min_total_population: float = 0` — reject runs whose summed observations are non-positive (legacy `_04_create_population_grid.py:146-154`).
- `to_curated`: catch all-nodata-grid edge case (e.g. project bbox over open ocean) and route to quarantine with a clear diagnostic instead of failing later in the indicator step.
- Performance: synthesize a ~1M-cell grid + matching raster; assert `to_curated` completes in <60s on commodity hardware. Pin in `tests/perf/` under the `make test-perf` target.

**Acceptance:**
- Tier 4 integration: zero-population fixture produces a run with status `failed` and the failure is attributed to the right task with a clean diagnostic.
- Tier 5 perf: 1M-cell zonal stats < 60s.

## Files changed

**Modified:**
- `pyproject.toml` — add rasterio, rio-cogeo, exactextract.
- `src/ghsci/loaders/builtins/population.py` — params, fingerprint (no change), fetch_raw (minor), standardize (full rewrite for raster branch), to_curated (full rewrite for raster branch), expectations.
- `tests/e2e/test_population_apply.py` — un-skip the raster-format test.

**Created:**
- `tests/unit/test_ghs_pop_loader_raster.py` — slice 1 unit tests (synthetic raster fixtures).
- `tests/contract/test_ghs_pop_loader_raster_contract.py` — slice 1 contract test.
- `tests/integration/test_ghs_pop_quarantine.py` — slice 3 integration (CRS quarantine, nodata-only).
- `tests/perf/test_ghs_pop_zonal_stats_perf.py` — slice 4 perf baseline.

## Verification

```bash
# Tier 1+2+3 (must pass after every slice)
make test-fast

# Tier 4 e2e (gate at slice 1 e2e + slice 3)
make test-pre-merge

# Tier 5 perf (slice 4)
make test-perf

# Full suite (release gate)
make test-all
```

## Reuse / DRY notes

- The loader contract (`@source_loader`, `fetch_raw`/`standardize`/`to_curated`, `LoaderContext`, `RawAsset`/`StandardizedAsset`/`CuratedWriteBatch`) is unchanged — slice 1 is purely an implementation swap inside `GhsPopLoader`.
- `_stage_source_file` (uploads sandbox from M6) keeps applying. Raster paths land in the same staged location and same content_sha256 fingerprinting.
- `apply_curated_write_batch` (M4 atomicity) keeps applying. Observations are written via the existing `ObservationRepository` path.
- `bulk_insert_features`'s content-equality no-op (M6 fix #28) keeps re-applies stable for grid_cells; raster ingestion does not produce features (only observations on existing cells), so no new equality logic is needed at that layer.

## Open architecture decisions

These are flagged here so they're not silently decided in code:

1. **Density (pop_per_sqkm) — observation or indicator?** Legacy persists density as a column on the population_grid table; `19_POPULATION_VERTICAL_SLICE.md` claim 3 says the canonical observation is `population_total` and density is downstream. M7 follows the architecture: density stays in the indicator. Confirm before slice 1 lands.
2. **Multi-band rasters.** GHS-POP is single-band; the param `raster_band: int = 1` is hard-coded. If we ever ingest multi-band products (e.g. WorldPop with age/sex strata), the loader needs per-band observation_keys. Out of scope for M7.
3. **Streaming vs in-memory mosaic.** Slice 2 will use `rasterio.merge.merge` which loads tiles into memory for the merge. Globally this would OOM; v2 documented the per-project bbox windowing pattern in `05_DATA_PIPELINE.md:48`. Tile mosaic should be done AFTER bbox-window selection, not before. Pin in slice 2 design.
