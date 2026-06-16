# M7 — Legacy Audit: GHS-POP Raster Ingestion

Per CLAUDE.md "Per-milestone legacy audit": every milestone begins with a deliberate "what does the legacy reference repo carry that this milestone must capture?" pass. M7 ships the real GHS-POP raster fetch (rasterio + rio-cogeo + exactextract), replacing the M5 placeholder CSV-backed `GhsPopLoader`.

**Reference repo:** https://github.com/healthysustainablecities/global-indicators (legacy v0; authoritative for behavior).

This is a **concept inventory**, not a file-by-file copy plan. v2 organizes ingestion under loader / Standardize / Curated zones (per `05_DATA_PIPELINE.md`); the legacy file structure does not map directly.

## Sourcing & configuration

**GHS-POP product.** Legacy uses **GHS-POP R2022A** targeting year 2020 (`process/configuration/regions/example_ES_Las_Palmas_2023.yml:129-176`, `process/configuration/templates/datasets.yml:101-144`). Multi-version support is templated (R2023A referenced in `sketch_config_gui.py`).

**CRS & spatial layout.** Native CRS is **Mollweide (ESRI:54009)** — a global equal-area projection. The product ships as a collection of tiles named like `GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17`. The legacy builds a virtual raster table across all tiles in the configured `data_dir` via `gdal.BuildVRT()` (`process/subprocesses/ghsci.py:1454`).

**Configuration knobs** (legacy yaml; map these to v2 `ProjectConfig.sources.population.params`):
- `data_dir` — folder path containing the tile set
- `crs_srid` (e.g. `ESRI:54009`) — raster native CRS
- `raster_nodata` (e.g. `-200`) — sentinel for missing cells
- `raster_band` (e.g. `1`) — which band carries population counts
- `resolution` (e.g. `100m`) — pixel size, used in derived-table naming
- `year_target` (e.g. `2020`) — analysis year for the product
- `pop_min_threshold` — cells below this count excluded from point sampling (downstream concern, documented for context)

## Pipeline

**Reprojection & clip** (`ghsci.py:1419-1530`). Three-stage:

1. VRT build across all tiles (line 1454).
2. Clip to buffered region: extract bbox via SQL on `buffered_urban_study_region`, fetch bounds in raster-native CRS, call `gdal.Translate(projWin=bbox)` (lines 1461-1470).
3. Reproject to project metric CRS (e.g. EPSG:5635 for Las Palmas) using `rasterio.warp.reproject` with `Resampling.nearest` (`_utils.py:2364-2400`).

**Aggregation to grid cells** (`ghsci.py:1493-1526`). Legacy uses **PostGIS `raster2pgsql` full vectorization**:

```text
raster2pgsql -d -s <project_srid> -I -Y -N <nodata> -t 1x1 <reprojected_tif> <table> | psql
```

Each pixel becomes a 1:1 row with geometry (ConvexHull of the cell). NoData/NULL cells are deleted via SQL: `DELETE ... WHERE (ST_SummaryStats(rast)).sum IS NULL` (line 1505). Population value extracted via `ST_SummaryStats(rast).sum` (line 1524), stored in `pop_est`.

**No exactextract or zonal-stats library is used.** The full raster is materialized as PostgreSQL rows; SQL operates on those rows. This is computationally expensive but exact.

**Density conversion** (`_04_create_population_grid.py:46-122`). GHS-POP is per-pixel counts (people per 100m × 100m cell). Legacy computes `pop_per_sqkm` in the **project metric CRS**:

```sql
ALTER TABLE population_grid ADD COLUMN pop_per_sqkm float;
UPDATE population_grid SET pop_per_sqkm = pop_est / area_sqkm;
```

with `area_sqkm = ST_Area(geom) / 1e6` (line 70). **Critically, area is computed in the project metric CRS, not Mollweide.** Pixel area in Mollweide varies with latitude; reprojecting to a local metric CRS makes area calculation valid.

The `pop_denominator` defaults to `pop_est` but is overridable via config (`ghsci.py:1182-1192`, `_get_population_denominator()`) — allows swapping total pop vs subpopulations without re-running the raster pipeline.

## Robustness

**NoData handling.** Cells with NoData (`-200` for GHS-POP) rejected during vectorization (line 1505). SQL DELETE ensures no NULL `(ST_SummaryStats(rast)).sum` reaches the grid.

**Output sanity check** (`_04_create_population_grid.py:140-154`). After grid creation, prints `.describe()` summary stats on `pop_est`. Exits with error if grid has ≤0 records OR sum ≤ 0. Sanity gate, not comprehensive.

**Spatial filtering.** Cells outside the buffered urban study region clipped at the gdal.Translate step (line 1470). Cells outside the unbuffered study region deleted post-vectorization (lines 58-69).

**Edge cases (not handled explicitly):**
- Antimeridian-spanning bbox: gdal.Translate would fail.
- Antarctica / missing GHS-POP coverage: implicit (product covers globe).
- Negative values: GHS-POP is unsigned int (0-65535 for R2022A), so n/a in practice; only the `-200` sentinel needs explicit handling.

## Performance characteristics

For a ~1M-cell city at 100m resolution:

- VRT build (per tile set, once): seconds-to-minutes.
- Clip (per project): seconds via gdal.Translate.
- Reproject (per project): minutes for ~1M cells.
- **Vectorize + SQL** (per project, dominant cost): **10-30 minutes** on commodity hardware. raster2pgsql generates ~1M rows; DELETE and UPDATE scan the full table.

No chunking; spatial index created post-hoc (`-I` flag + GIST on geometry, line 1522). No progress indication during long vectorization.

## What v2 M7 must carry

Each item below cites the legacy file:line that encodes the behavior.

1. **Mollweide-native ingestion** — decode CRS in fetch step; record in `file_asset.metadata_json.crs` per `19_POPULATION_VERTICAL_SLICE.md:58`. *Legacy: `ghsci.py:1443-1457`.*

2. **Per-product NoData sentinel** — apply during COG standardization, reject cells with the NoData value before zonal stats. *Legacy: `ghsci.py:1495` (`-N` flag), `datasets.yml:154` (`raster_nodata: -200`).*

3. **Reprojection to project metric CRS before area calculation** — population density requires area in the project CRS, not Mollweide. v2 with exactextract can compute per-cell area post-stats; the conversion must still happen in project CRS. *Legacy: `ghsci.py:1474-1484` + `_utils.py:2364-2400`.*

4. **People/km² density convention** — `pop_per_sqkm = pop_est / area_sqkm` where area is `ST_Area / 1e6`. v2 must produce the same units. *Legacy: `_04_create_population_grid.py:71` and `:70`.*

5. **Spatial filtering to buffered study region** — clip cells outside the buffered urban region. *Legacy: `ghsci.py:1461-1470` + `_04_create_population_grid.py:58-69`.*

6. **Tile-based source organization** — multi-tile fetch + aggregation, OR declared single-mosaic-input assumption. *Legacy: `ghsci.py:1449-1454`.*

7. **Sanity validation on output** — reject runs producing zero observations or negative total population. *Legacy: `_04_create_population_grid.py:146-154`.*

## What v2 M7 must replace

1. **PostGIS `raster2pgsql` full vectorization → exactextract**. Exactextract computes zonal stats without materializing the raster as rows. Combined with rio-cogeo (Cloud-Optimized GeoTIFF) and DuckDB ≥ 1.1 spatial, v2 avoids the PostGIS dependency entirely. Order-of-magnitude speedup expected on large grids. *Legacy to replace: `ghsci.py:1493-1530`.*

2. **GDAL CLI `gdal.Translate` → rasterio**. v2 already specifies rasterio in the dep stack; use it end-to-end. *Legacy to replace: `ghsci.py:1470`.*

3. **VRT of tiles → mosaicked COG at Standardize**. Make the standardized asset a single self-contained file (rio-cogeo merge or `gdal.BuildVRT` → COG export); do not require the standardized step to leave a VRT pointing at separate tile files. Atomic in `standardize()`. *Legacy to replace: `ghsci.py:1454`.*

4. **PostGIS spatial functions → DuckDB spatial**. ST_ConvexHull, ST_Area, ST_Intersects, GIST indexes — all replaceable in DuckDB ≥ 1.1. *Legacy to replace: `ghsci.py:1521-1522`.*

## Integration sketch for v2 M7

The audit is a contract for the implementation plan, not the plan itself. Concretely M7 will need:

- **Fetch step**: download/locate tiles; verify Mollweide CRS via rasterio metadata; record per-tile checksums + URL in `file_asset.metadata_json`.
- **Standardize step**: mosaic tiles → single COG via rio-cogeo; persist `crs`, `raster_nodata`, `raster_band` in metadata; the standardized COG is the immutable input the loader sees.
- **Curated step (`GhsPopLoader.derive`)**:
  - Receive standardized COG path + grid cells (upstream `GridLoader` result).
  - exactextract `sum` zonal stats per cell.
  - Compute per-cell area in project CRS.
  - Emit `population_total` observation (raw count) AND `pop_per_sqkm` (density). Or compute density at the indicator layer; architecture decision needed (`19_POPULATION_VERTICAL_SLICE.md` claim 3 specifies `population_total` as the canonical observation).
- **Validation**: reject runs with zero observations or negative aggregate.

Distinctly v2 improvements over the legacy:

- Single standardized COG instead of tile-dependent VRT.
- Exactextract instead of full raster vectorization (estimated 10-100× speedup on ~1M-cell grids).
- DuckDB spatial in place of PostGIS — single-file deployment, no external DB.
- GeoParquet 1.1 output option at the Serving zone (not present in legacy).
