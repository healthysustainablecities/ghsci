# Raster Value Tiles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every lattice raster on the map (grid indicators, Population, satellite composites) is served as 24-bit value tiles by the existing API and coloured in the browser by MapLibre. This replaces the grid pyramid, the baked grid archive, `?indicator=` tiles and the whole-band raster route.

**Architecture:**
- **Publication:** after a run publishes, each current `grid_cell` result set (and the grid's population) is written once as a float32 COG in `{artifact_root}/rasters/{digest}.tif`. Each composite band shown is hard-linked there as `{layer_key}.b{band}.tif`.
- **Route:** one route renders a tile from that directory with no database read.
  - Below `exact_zoom`, it bins whole cells by centre (ADR 0015's block rule).
  - From `exact_zoom` up, it warps nearest.
  - It encodes integer codes in an RGB PNG.
- **Browser:** MapLibre decodes the codes with `raster-dem` custom encoding and colours them with `color-relief` class runs. Hover projects the pointer into the lattice with proj4js.

**Tech Stack:** Python 3.12, rasterio with GDAL 3.12, pyproj, numpy, FastAPI; SvelteKit, MapLibre GL JS 6.18 through svelte-maplibre-gl 2.2 (`RasterDEMTileSource`, `ColorReliefLayer`), proj4js 2.23.

**Spec:** `docs/adr/0027-rasters-are-served-as-value-tiles.md`. Background on the code: ADR 0015 (block rule), ADR 0022 (composites).

## Global Constraints

**Development rules (from the owner):**
- Remove everything not strictly needed: no dead code, no duplication, no shims. Breaking existing projects is acceptable; they recompute.
- Never edit an applied migration; write the next number (DuckDB project `0019_…`, Postgres `0026_…`, appended to `_MIGRATIONS` in `storage_postgres/_connection.py`). Destructive migrations carry `-- migration-lint: destructive drop-table -- <why>`.
- Stage specific files, never `git add -A`. Never stage `docs/architecture/METHODOLOGY_DECISIONS.md`. Never bare `git stash`.
- Run Python through the project `.venv` (DuckDB 1.5.2+). Gates: ruff (line length 88), `mypy --strict src/ghsci src/ghsci_server`, and in `svelte/`: `npm run check`, `npm run lint`, `npm test`.
- Every new route gets an entry in `tests/_support/route_policy.py`, and in `src/ghsci/api/token_scopes.py` if it is project-scoped.

**Raster files:**
- Grid COG: float32, NaN for no data, 256 px blocks, DEFLATE with `PREDICTOR=3`, no overviews, written to a temporary name then `os.replace`.
- The block rule is written as GDAL tag `GHSCI_RULE` with value `peak`, `mean`, `weighted` (from `block_rule`) or `nearest` (composites).
- Bands: one for `peak` and `mean`. Three for `weighted`, in this order:
  1. `value × w`;
  2. `w`, the population with a missing population read as 0, and NaN where the value is NaN;
  3. `value`.
- A cell holds a value only if it is in `reporting_scope_feature_ids(…, "grid_cell")` and has a finite value as `/values` returns it (`list_values_for_set`). Everything else is NaN.

**Encoding:**
- `code = round((value - vmin) / step) + 1`, where `step = (vmax - vmin) / (2**24 - 2)`, or `1.0` when `vmax == vmin`.
- Code 0 is no data. RGB PNG, no alpha: `r = code >> 16`, `g = (code >> 8) & 255`, `b = code & 255`.
- `exact_zoom` is the first z whose Web Mercator pixel (`40075016.686 / (256 * 2**z)`) is smaller than the narrowest Web Mercator width of any cell edge of the lattice's extent. `maxzoom = exact_zoom + 2`.

**Route:**
- Keys match `^[0-9a-f]{64}$` (grid) or `^[0-9a-f]{16,64}\.b[1-9][0-9]?$` (composite).
- Paths:
  - tiles at `GET /api/v1/projects/{project_id}/rasters/{key}/{z}/{x}/{y}.png`;
  - TileJSON at `GET /api/v1/projects/{project_id}/rasters/{key}.json`.
- Answers:
  - an empty or out-of-bounds tile is 204;
  - a missing file is 404;
  - every answer is `PRIVATE_IMMUTABLE`.
- Renders run under `app.state.raster_render_limiter = anyio.CapacityLimiter(4)`.
- The route never calls `ensure_project_readable`. `require_project` comes from the router mount.

**Browser:**
- `raster-dem` custom encoding: `redFactor 65536`, `greenFactor 256`, `blueFactor 1`, `baseShift 0`, `tileSize 256`.
- `color-relief` uses `resampling: 'nearest'`, with stops as class runs clipped to `[1, 2**24 - 1]` and strictly ascending.

## Review Focus

1. **A fixed scale whose breaks all fall outside the data, or a constant layer.** Expected: the layer still renders as one class, never an invalid `interpolate`. Test: `classRunStops` in Task 6, the `fixed scale outside data` and `constant layer` cases.
2. **A cell of the buffer ring, or a non-finite value.** Expected: never painted, and never part of a zoomed-out block. Test: `test_buffer_ring_cells_are_nan` in Task 3.
3. **A weighted block where every cell has missing or zero population.** Expected: it shows the plain mean, not nothing. Test: `test_weighted_block_with_no_population_falls_back_to_mean` in Task 2.
4. **A tile request during a run (DuckDB locked) or for another project's key.** Expected: the tile is served during the run; another project's key is 404. Tests: `test_tile_served_while_project_db_is_locked` and `test_key_of_another_project_is_404` in Task 4.
5. **A rerun that changes values and leaves the breaks equal.** Expected: the map shows the new values, never old tiles under new stops. Test: the `new key re-creates source and layer` component test in Task 7.

---

### Task 1: The grid records its lattice

**Files:**
- Modify: `src/ghsci/loaders/builtins/raster_grid.py`. `_lattice_transform` (~1300) and `_lattice_crs` (~1366) already compute it; the canonical grids use `_grid_registry.GridDefinition`.
- Create: `src/ghsci/spatial/lattice.py`
- Test: `tests/unit/spatial/test_lattice.py`, `tests/contract/test_grid_lattice_contract.py`

**Interfaces:**
- Produces:
  - `Lattice(NamedTuple)`, with `crs: str` (a PROJ string) and `transform: tuple[float, float, float, float, float, float]` (affine a, b, c, d, e, f, rows from the north). `row` and `col` index into it.
  - `grid_lattice(project_backend) -> Lattice | None`, which reads the `lattice` entry of the current `raster_grid` loader output's `batch_details_json`.
  - `cell_square(lattice, row, col) -> tuple[float, float, float, float]` (minx, miny, maxx, maxy in the lattice CRS).

- [ ] **Step 1: Write the failing contract test** `test_every_grid_strategy_records_a_lattice_matching_its_cells`. It runs, for each grid strategy (canonical Mollweide, metric UTM, legacy resample, `raster_pixels`), the existing loader fixtures (`tests/_support` factories). Assert that `grid_lattice` is not None, and that for 50 sampled cells `cell_square(lattice, row, col)` reprojected to EPSG:4326 equals the stored cell polygon's bounds within 1e-7°.
- [ ] **Step 2: Run it.** Run `.venv/bin/pytest tests/contract/test_grid_lattice_contract.py -v`. Expected: FAIL, `grid_lattice` is not defined.
- [ ] **Step 3: Implement.** The loader puts `{"lattice": {"crs": …, "transform": [...]}}` into the batch details for every strategy. If a strategy's `row` and `col` are global rather than local indices, offset the transform so they index it. Record a ruling either way.
- [ ] **Step 4: Unit test** `test_cell_square_follows_the_transform`, with a hand transform, a north-up cell at (2, 3).
- [ ] **Step 5: Run both tests and the loader suite.** Run `.venv/bin/pytest tests/contract/test_grid_lattice_contract.py tests/unit/spatial/test_lattice.py tests -k raster_grid -q`. Expected: PASS.
- [ ] **Step 6: Commit**

```bash
git add src/ghsci/loaders/builtins/raster_grid.py src/ghsci/spatial/lattice.py tests/unit/spatial/test_lattice.py tests/contract/test_grid_lattice_contract.py
git commit -m "feat(grid): record the grid lattice with the loader output"
```

### Task 2: Value raster core (pure)

**Files:**
- Create: `src/ghsci/spatial/value_raster.py`
- Test: `tests/unit/spatial/test_value_raster.py`

**Interfaces:**
- Produces:
  - `RasterFacts(BaseModel)`, with fields:
    - `vmin: float`, `step: float`, `rule: Literal["peak","mean","weighted","nearest"]`;
    - `crs: str` (a PROJ string), `transform: list[float]`, `width: int`, `height: int`;
    - `bounds: tuple[float,float,float,float]` (degrees);
    - `exact_zoom: int`, `minzoom: int`, `maxzoom: int`;
    - `percentiles: list[float]` (from `distributions.percentile_sample`).
  - `raster_facts(path: Path, band: int = 1) -> RasterFacts | None`. It returns None when there is no finite value.
  - `encode_codes(values: np.ndarray, facts: RasterFacts) -> np.ndarray`, giving uint8 of shape (3, h, w).
  - `render_tile(path: Path, band: int, facts: RasterFacts, z: int, x: int, y: int) -> bytes | None`. It returns PNG bytes, or None when the tile is empty.

- [ ] **Step 1: Write the failing tests.** Each uses a synthetic COG written in a temporary directory.

```python
def test_codes_round_trip_within_half_a_step(): ...  # |decode(encode(v)) - v| <= step/2; vmin -> code 1; vmax -> 2**24-1
def test_constant_layer_uses_step_one(): ...        # vmin == vmax -> step == 1.0, code 1
def test_nan_is_code_zero(): ...
def test_peak_block_keeps_a_lone_count(): ...       # one cell = 3 among zeros, z8 tile max code decodes to 3
def test_mean_block_is_sum_over_count_of_cell_centres(): ...  # equals brute-force mean of cells whose 3857 centre lies in the pixel
def test_weighted_block_is_sum_vw_over_sum_w(): ...
def test_weighted_block_with_no_population_falls_back_to_mean(): ...
def test_nearest_from_exact_zoom_never_mixes_cells(): ...  # integer cells -> every decoded pixel is an integer cell value
def test_block_rule_has_no_raster_edge_error(): ...  # binned tile identical whether or not the source is NaN-padded
def test_tile_outside_bounds_is_none(): ...
def test_exact_zoom_uses_narrowest_mercator_width(): ...  # 100 m Mollweide cell at 60°N vs 0°N
def test_png_has_no_alpha(): ...
```

- [ ] **Step 2: Run them.** Run `.venv/bin/pytest tests/unit/spatial/test_value_raster.py -v`. Expected: FAIL, import error.
- [ ] **Step 3: Implement.**
  - **Below `exact_zoom`:** read the window covering the tile's footprint in the lattice CRS, project the centres of the finite cells to EPSG:3857 with `pyproj.Transformer(always_xy=True)`, and index them into 256×256. Use `np.bincount` for count and sums, and `np.maximum.at` for `peak`. `weighted` is `Σb1/Σb2`, falling back to `Σb3/count` where `Σb2 == 0`.
  - **From `exact_zoom` up:** `rasterio.warp.reproject(..., resampling=nearest, src_nodata=nan)` onto the tile grid.
  - **`rule == "nearest"`:** always the nearest warp.
  - **PNG:** encode with rasterio's PNG driver in a `MemoryFile`, with 3 bands as uint8.
- [ ] **Step 4: Run the tests.** Same command. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add src/ghsci/spatial/value_raster.py tests/unit/spatial/test_value_raster.py
git commit -m "feat(map): value raster facts, encoding and tile rendering"
```

### Task 3: Write the rasters at publication

**Files:**
- Create: `src/ghsci/orchestration/rasters.py`
- Modify:
  - `src/ghsci/orchestration/orchestrator.py`: after `publish_generation` (~845-857) and in the data-preparation path, call `publish_rasters`.
  - `src/ghsci/spatial/pmtiles.py`: extract the reporting-scope digest from `_archive_inputs` (~393-399) into `scope_digest(project_backend, grain) -> str` and use it in both places.
- Test: `tests/integration/test_raster_publication.py`

**Interfaces:**
- Consumes: `grid_lattice`, `Lattice` (Task 1); `RasterFacts`, `raster_facts` (Task 2).
- Produces:
  - `RASTER_FORMAT_VERSION = 1`.
  - `rasters_dir(artifact_root: Path) -> Path`, which is `artifact_root / "rasters"`.
  - `grid_raster_key(project_backend, result_set_id: UUID | None, *, attribute: str | None = None) -> str | None`. Exactly one of `result_set_id` and `attribute` is given. The key is the sha256 hex of: the result set id or the attribute's `digest_current_observations`, `scope_digest(…, "grid_cell")`, the lattice, the population digest for `weighted`, and `RASTER_FORMAT_VERSION`. It is None when the project has no lattice.
  - `composite_raster_key(layer_key: str, band: int) -> str`, which is `f"{layer_key}.b{band}"`.
  - `publish_rasters(project_backend, artifact_root: Path) -> set[str]`. It writes the missing grid COGs for every current `grid_cell` result set and for `population_total` (rule `peak`, since it is a count), hard-links every composite band listed in `LAYER_REGISTRY` (`raster_band`), and returns the set of current keys.

- [ ] **Step 1: Write the failing tests**, on a seeded city fixture:

```python
def test_each_grid_result_set_gets_one_cog_named_by_its_key(): ...
def test_buffer_ring_cells_are_nan(): ...          # a cell outside reporting_scope_feature_ids reads NaN
def test_weighted_indicator_has_three_bands_with_one_mask(): ...
def test_rule_tag_follows_block_rule(): ...         # GHSCI_RULE in {"peak","mean","weighted"}
def test_an_existing_file_is_not_rewritten(): ...   # mtime unchanged on a second call
def test_a_layer_with_no_finite_value_writes_no_file(): ...
def test_composite_band_is_a_hard_link(): ...       # os.stat(...).st_ino equals the loader file's
def test_key_changes_with_format_version(monkeypatch): ...
```

- [ ] **Step 2: Run them.** Run `.venv/bin/pytest tests/integration/test_raster_publication.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `rasters.py`, and call it from the orchestrator after publication.** Composite files are written with `nodata=None` (float64 hot-season). The route passes `src_nodata=nan`, so nothing changes in the loaders. Confirm that `layer_key` is lowercase hex, and record a ruling if it is not.
- [ ] **Step 4: Run the tests, plus `tests -k "publication or orchestrator" -q`.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add src/ghsci/orchestration/rasters.py src/ghsci/orchestration/orchestrator.py src/ghsci/spatial/pmtiles.py tests/integration/test_raster_publication.py
git commit -m "feat(map): write grid value rasters and link composite bands at publication"
```

### Task 4: Tile route and TileJSON

**Files:**
- Create: `src/ghsci/api/routes/rasters.py`
- Modify:
  - `src/ghsci/api/app.py`: mount the router with `project_scoped`, and add `raster_render_limiter`.
  - `tests/_support/route_policy.py` and `src/ghsci/api/token_scopes.py`: add the new routes.
- Test: `tests/integration/test_rasters_api.py`

**Interfaces:**
- Consumes:
  - `rasters_dir` (Task 3);
  - `raster_facts`, `render_tile` (Task 2);
  - `ProjectLifecycle(...).artifacts_dir(project_id)`;
  - `app.state.map_tile_cache` and `map_tile_cache_limiter`, using the pattern of `routes/layers.get_layer_tile`;
  - `PRIVATE_IMMUTABLE` from `api/etag.py`.
- Produces:
  - `GET …/rasters/{key}.json` returns `RasterTileJson`: `tilejson "3.0.0"`, `tiles: [url]`, `tileSize 256`, `bounds`, `minzoom`, `maxzoom`, plus the `RasterFacts` fields. It is cached under `raster-json:{project_id}:{key}`.
  - `GET …/rasters/{key}/{z}/{x}/{y}.png` returns PNG, 204 or 404. It is cached under `raster:{project_id}:{key}:{z}:{x}:{y}`, with `b""` for 204.

- [ ] **Step 1: Write the failing tests:**

```python
def test_tilejson_lists_tiles_bounds_and_facts(): ...
def test_tile_png_decodes_to_the_cell_values(): ...
def test_empty_tile_is_204_and_cached(): ...
def test_malformed_key_is_422_or_404_without_touching_disk(): ...  # "../x", "ABC", 63 hex
def test_key_of_another_project_is_404(): ...
def test_tile_served_while_project_db_is_locked(): ...  # tracked DuckDB worker: tiles still 200
def test_answers_are_private_immutable(): ...
def test_renders_never_exceed_the_limiter(): ...       # 10 concurrent misses, max in-flight renders == 4
def test_disconnected_client_does_not_render(): ...
```

- [ ] **Step 2: Run them.** Run `.venv/bin/pytest tests/integration/test_rasters_api.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The route checks `request.is_disconnected()` before it takes a render slot and again after.
  - It opens the dataset per render with `rasterio.Env(GDAL_CACHEMAX=64)`.
  - It runs renders with `anyio.to_thread.run_sync(..., limiter=app.state.raster_render_limiter)`.
  - It reads no database.
- [ ] **Step 4: Run the tests, plus `tests/unit/api -q`** (route policy and coverage). Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add src/ghsci/api/routes/rasters.py src/ghsci/api/app.py tests/_support/route_policy.py src/ghsci/api/token_scopes.py tests/integration/test_rasters_api.py
git commit -m "feat(api): raster value tiles and TileJSON"
```

### Task 5: The APIs hand out TileJSON URLs

**Files:**
- Modify:
  - `src/ghsci/api/workspace.py`: `WorkspaceIndicatorDescriptor` (~69) gains `raster_url: str | None`.
  - `src/ghsci/api/layers_service.py`: for `grid_cell` and the three composite entries, `LayerManifestEntry.raster_url` becomes the TileJSON URL. `tile_url_template` and `pmtiles_url` are dropped for `grid_cell`.
  - `src/ghsci/api/layer_registry.py`: `grid_cell` gets `transport_hint="raster"`; remove `value_scale` and the pyramid NOTE.
  - `openapi.json` and `svelte/src/lib/api/schema.d.ts` (`make generate-api`).
- Test: extend `tests/contract/test_layer_transport_contract.py` and the workspace tests.

**Interfaces:**
- Consumes: `grid_raster_key`, `composite_raster_key`, `rasters_dir` (Task 3).
- Produces: `raster_url = f"/api/v1/projects/{pid}/rasters/{key}.json"`, present only when the file exists. The frontend reads it from the descriptor (indicators) and from the manifest entry (Population, composites).

- [ ] **Step 1: Write the failing tests:**
  - `test_grid_indicator_descriptor_carries_raster_url_when_file_exists`;
  - `test_descriptor_has_no_raster_url_before_the_file_exists`;
  - `test_population_and_composites_carry_tilejson_urls`;
  - `test_grid_cell_has_no_vector_tile_url`.
- [ ] **Step 2: Run them.** Run `.venv/bin/pytest tests/contract/test_layer_transport_contract.py -v -k raster`. Expected: FAIL.
- [ ] **Step 3: Implement, then `make generate-api`.**
- [ ] **Step 4: Run** `.venv/bin/pytest tests/contract tests/unit/api -q`. Expected: PASS.
- [ ] **Step 5: Commit** the files above, with message `feat(api): workspace and manifest give raster TileJSON URLs`.

### Task 6: Frontend value-raster helpers (pure)

**Files:**
- Modify: `svelte/package.json` (add `proj4@^2.23.0`).
- Create: `svelte/src/lib/map/valueRaster.ts`, `svelte/src/lib/map/valueRaster.test.ts`

**Interfaces:**
- Consumes: `ChoroplethScale` from `$lib/choropleth`; the TileJSON shape (Task 4).
- Produces:
  - `type RasterTileJson`.
  - `codeOf(value: number, tj: RasterTileJson): number`.
  - `valueOf(code: number, tj: RasterTileJson): number | null`, where code 0 gives null.
  - `classRunStops(scale: ChoroplethScale, tj: RasterTileJson, transparentBelow?: number): ExpressionSpecification`. It returns `['interpolate', ['linear'], ['elevation'], …]`. Each class is a constant run over `[codeOf(lower), codeOf(upper) - 1]`, clipped to `[1, 2**24 - 1]`. Empty classes are dropped, the stops are strictly ascending, and code 0 and values below `transparentBelow` are transparent.
  - `cellAt(lngLat: [number, number], tj: RasterTileJson): {row: number, col: number, ring: [number, number][]} | null`.

- [ ] **Step 1: Write the failing tests:**
  - a value equal to a break gets the upper class;
  - a fixed scale outside the data;
  - a constant layer;
  - a break below `vmin`;
  - stops are strictly ascending for 1–9 classes;
  - `cellAt` round-trips cell centres for UTM, Mollweide and EPSG:4326 lattices;
  - `valueOf(codeOf(v))` is within `step / 2`.
- [ ] **Step 2: Run them.** Run `cd svelte && npx vitest --run src/lib/map/valueRaster.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again.** Expected: PASS.
- [ ] **Step 5: Commit** `svelte/package.json`, `svelte/package-lock.json` and the two files, with message `feat(map): value-raster codes, class-run stops and lattice hover`.

### Task 7: One raster layer component, wired into the maps

**Files:**
- Create: `svelte/src/lib/components/map/ValueRasterLayer.svelte`, plus its component test.
- Modify:
  - `svelte/src/lib/components/results/ResultsMapImplementation.svelte`: the grid indicator becomes a `ValueRasterLayer`. Remove the `VectorTileSource` slots, `whenSourceReady`, the 409/503 retry loop and `promoteId`/`nativeMinZoom` for the grid.
  - `svelte/src/lib/analysis/resultsController.svelte.ts`: remove `bakes`, `tileSourceUrls`, `PaintFrame.tiles` and `hideBelow`; the frame carries the `raster_url`.
  - `ManifestLayers.svelte`: `transport === 'raster'` renders a `ValueRasterLayer`.
  - `LayerPanel.svelte` and `RasterLegend.svelte`: the legend comes from the TileJSON percentiles.
  - `layerCatalog.ts`: the Population threshold becomes `transparentBelow`.
  - `+page.svelte`: "Not on the map yet" shows when `raster_url` is null.
- Delete: `RasterLayer.svelte`, `raster.ts`, `raster.test.ts`, `sourceSwap.ts`, `sourceSwap.test.ts`, and `layerRasterQuery` in `api/layers.ts`.

**Interfaces:**
- Consumes: Task 6 helpers; svelte-maplibre-gl `RasterDEMTileSource`, `ColorReliefLayer`; `UNDER_VECTORS` from `surfaces.ts`.
- Produces: `<ValueRasterLayer url={tilejsonUrl} scale={ChoroplethScale} transparentBelow? opacity? beforeId? onHover?>`. It is keyed by `url`, so a new key re-creates the source and the layer. On hover it highlights the cell ring as a one-feature GeoJSON line and reports `{row, col, value}`, where `value` is read at the cell centre from the `maxzoom` tile. That tile is fetched and decoded with `createImageBitmap(blob, {colorSpaceConversion: 'none', premultiplyAlpha: 'none'})` and cached per tile.

- [ ] **Step 1: Write the failing component tests** (vitest browser project, `*.svelte.test.ts`):
  - `renders a raster-dem source with integer-code factors and tileSize 256`;
  - `color-relief uses nearest resampling and classRunStops`;
  - `new key re-creates source and layer`;
  - `hover reports the cell value at its centre`;
  - `no raster_url shows map-blocked`.
- [ ] **Step 2: Run them.** Run `cd svelte && npx vitest --run ValueRasterLayer`. Expected: FAIL.
- [ ] **Step 3: Implement and rewire. Delete the listed files and fix every importer**, using `rg "sourceSwap|RasterLayer|raster\.ts|layerRasterQuery|bakes\(" svelte/src`.
- [ ] **Step 4: Run** `cd svelte && npm run check && npm run lint && npm test`. Expected: PASS.
- [ ] **Step 5: Commit** the created, modified and deleted files by path, with message `feat(map): grid, population and composites draw as value rasters`.

### Task 8: Remove the grid pyramid, the bake and `?indicator=`

**Files** (from the inventory, ADR 0027 "Removed"):
- `src/ghsci/spatial/grid_pyramid.py`: delete.
- `src/ghsci/spatial/pmtiles.py`:
  - remove `PYRAMID_*`, `pyramid_block_m`, `FeaturePolicy` "pyramid", the `grid_cell` `TileBuildSpec`, the `bake_indicators` field, `_BAKE_PLAN_VERSION`, `MAX_BAKED_INDICATORS`, `_bake_order`, `bakeable_slugs` and the pyramid branch of `_build_archive`;
  - `_archive_inputs` loses `baked`;
  - keep `MAX_DYNAMIC_TILE_FEATURES`.
- `src/ghsci/storage/interfaces/feature.py`:
  - remove `GridBlock`, `TileIndicator`, `GridPyramidBuild`, `grid_pyramid_exists`, `build_grid_pyramid`, `grid_block_rows`, `baked_indicator_slugs`, `baked_result_set_ids`, `export_layer_overviews_flatgeobuf`, and the `include_indicators` parameters;
  - `read_layer_tile` loses `pyramid_key` and `indicator`;
  - keep `block_rule` and `BlockRule`.
- `src/ghsci/storage/duckdb/tile.py` and `duckdb/feature.py`; `src/ghsci_server/storage_postgres/tile.py` and `storage_postgres/feature.py`:
  - remove the same methods and the aggregate, pyramid and indicator branches;
  - remove `pop_weighted_block_agg_sql`. Its rule now lives in `value_raster.render_tile`.
- `src/ghsci/orchestration/publication.py`: remove `_pyramid_thread`, `_start_pyramid` and `baked_specs`.
- `src/ghsci/api/routes/layers.py`:
  - remove `indicator` and `_tile_indicator` from `get_layer_tile`, the indicator part of `_tile_cache_key`, the pyramid read and `get_layer_raster`;
  - remove the `layer_raster.py` imports.
- `src/ghsci/api/layer_raster.py`: delete.
- `src/ghsci/api/layers_service.py`: remove `baked_result_sets`, `_baked_result_sets`, `raster_file`, `_raster_key`, `RASTER_KEY_LENGTH` and the `pyramid` / `native_min_zoom` manifest fields.
- `src/ghsci/api/errors.py` and `docs/errors.md`: remove `IndicatorTileRequestError` and `GridPyramidUnavailableError`.
- Tests: delete or trim these:
  - `test_grid_pyramid_contract.py`, `test_indicator_tile_contract.py`, `duckdb/test_indicator_tile_plan.py`, `test_grid_pyramid_publication.py`, `test_layer_raster.py`, `tests/e2e/test_layer_raster_endpoint.py`;
  - the pyramid, bake and raster cases in `test_pmtiles_build_policy.py`, `test_feature_observation_contract.py`, `test_layer_transport_contract.py`, `test_layers_api.py`, `test_pmtiles_materialization.py`, `test_pmtiles_republish.py`, `test_layers_registry.py`, `test_publication_principal.py`, `test_postgres_tile_plans.py`;
  - `bench/bench_grid_tiles.py` pyramid parts.

- [ ] **Step 1: Delete and trim**, guided by `rg -l "grid_pyramid|PYRAMID_|pyramid_key|TileIndicator|baked_result|bakeable_slugs|MAX_BAKED|layer_raster|LayerRaster|IndicatorTileRequest|GridPyramidUnavailable|pop_weighted_block_agg_sql|include_indicators" src tests bench scripts docs`.
- [ ] **Step 2: Run** that `rg` again. Expected: matches only in ADRs and superseded plans.
- [ ] **Step 3: Run** `.venv/bin/pytest -m "unit or contract" -q && .venv/bin/mypy src/ghsci src/ghsci_server && .venv/bin/ruff check src tests`. Expected: PASS.
- [ ] **Step 4: Commit** by path, with message `refactor(map): remove the grid pyramid, baked grid archive, indicator tiles and whole-band raster route`.

### Task 9: Drop the pyramid tables

**Files:**
- Create:
  - `src/ghsci/migrations/v1/project/0019_drop_grid_pyramid.sql`, which drops `curated.grid_block`, `curated.grid_cell_block` and `rt_grid_block_geometry`;
  - `src/ghsci_server/storage_postgres/migrations/0026_drop_grid_pyramid.sql`, which drops both tables and does `CREATE OR REPLACE` on `ensure_project_partitions`, `refresh_project_statistics`, `delete_project_data` and `purge_project_data` from 0024 without the two tables.
- Modify:
  - `src/ghsci_server/storage_postgres/_connection.py` (`_MIGRATIONS`);
  - `backend.py` (`_PROJECT_TABLES_CHILD_FIRST`);
  - `_partitions.py` (`PARTITIONED_TABLES`);
  - `src/ghsci_server/migrate.py` (`_SKIPPED`, docstring);
  - both `CHECKSUMS.txt` (`make migration-checksums`);
  - `tests/fixtures/schema_baseline.txt`;
  - `tests/contract/duckdb/test_schema_invariants.py`, `test_postgres_sql_identifiers.py`, `test_postgres_runtime_roles.py`, `test_postgres_rls.py`, `test_postgres_project_schema.py`, `test_migration_lint.py`.

- [ ] **Step 1: Write the failing test** `test_pyramid_tables_are_gone_after_migration` in each edition's schema test.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write the migrations and update the lists.**
- [ ] **Step 4: Run** `make migration-lint && .venv/bin/pytest tests/unit/storage/test_migration_checksums.py tests/contract/duckdb -q`, and the Postgres integration tests if a Postgres is available. Expected: PASS.
- [ ] **Step 5: Commit** by path, with message `refactor(storage): drop the grid pyramid tables`.

### Task 10: Pruning and maintenance

**Files:**
- Modify:
  - `src/ghsci/orchestration/rasters.py`: add `prune_rasters`.
  - `src/ghsci/orchestration/orchestrator.py`: call it next to `_prune_superseded_results` (~870).
  - `src/ghsci/api/maintenance_service.py`: in `reclaim_project_space`, include rasters in the report and in the reclaimed bytes.
- Test: `tests/integration/test_raster_publication.py`, `tests/unit/api/test_maintenance_*`.

**Interfaces:**
- Produces: `prune_rasters(artifact_root: Path, keep: set[str], *, dry_run: bool = False) -> int`, which returns the bytes freed. It removes `*.tif` files in `rasters/` that are not in `keep`, and stray `*.tmp` files. Removing a hard link never touches the loader's file.

- [ ] **Step 1: Write the failing tests:**
  - `test_superseded_raster_is_pruned_after_rerun`;
  - `test_pruning_a_composite_link_keeps_the_loader_file`;
  - `test_reclaim_reports_raster_bytes`;
  - `test_reset_and_delete_remove_rasters`. `remove_all` and reset already remove the artifacts directory; assert it.
- [ ] **Step 2: Run them.** Expected: FAIL (except the reset test, which may already pass; keep it as a guard).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/pytest tests/integration/test_raster_publication.py tests/unit/api -q`. Expected: PASS.
- [ ] **Step 5: Commit** by path, with message `feat(maintenance): prune superseded value rasters`.

### Task 11: Fixtures, end-to-end tests and docs

**Files:**
- Modify:
  - `scripts/make_grid_pmtiles_fixture.py`: delete it. Add a raster fixture writer to `svelte/tests/e2e/deterministic/artifact-fixtures.ts`, serving a TileJSON and PNG tiles.
  - `fixtures.ts`: remove the allowed-409 pattern.
  - `artifact-states.spec.ts` and `qualification/switching.spec.ts`: the baked and dynamic cases become one raster case.
  - `mapErrors.ts` and its test: remove the 409 retry.
  - Docs: `docs/architecture/17_API_DESIGN.md` (raster routes replace `/raster` and the dynamic-indicator section), `18_FRONTEND_ARCHITECTURE.md` (the raster layer, no double buffer), `26_FRONTEND_PERFORMANCE.md` (budgets for raster tiles).
  - ADRs 0012, 0015 and 0022: the status notes are already written.

- [ ] **Step 1: Update the fixtures and specs.** Write the e2e test `a grid indicator paints its classes and hover shows the cell value`. It screenshots-samples 20 known cell centres for their class colour, and hovers 10 of them for value and outline.
- [ ] **Step 2: Run** `cd svelte && npm run test:e2e`. Expected: PASS.
- [ ] **Step 3: Update the docs.** Run `rg -n "pyramid|baked|indicator=|/raster\b|double buffer" docs/architecture`. Expected: no stale mentions.
- [ ] **Step 4: Commit** by path, with message `test(map): value-raster fixtures and e2e; docs follow ADR 0027`.

### Task 12: Close the ADR's "Not proven yet" gate

**Files:**
- Create: `bench/bench_raster_tiles.py`, which serves sustained views through one uvicorn process and prints views/s and other-call latency for 5, 10 and 25 users.
- Modify: `docs/adr/0027-rasters-are-served-as-value-tiles.md` ("What was measured" and "Not proven yet").

- [ ] **Step 1: On real Rome and Las Palmas projects** (run in place, not on a copied folder), check the map in Chromium, WebKit and Firefox:
  - **classes:** the class colour of every cell centre in view against `/values` classes;
  - **hover:** 200 cells;
  - **weighted indicator:** check one;
  - **composites:** check NDVI and LST.

  Expected: 100 % right.
- [ ] **Step 2: Run** `.venv/bin/python bench/bench_raster_tiles.py --project <rome> --users 5,10,25`. Record views/s and other-call p50/max in the ADR.
- [ ] **Step 3: Move the proven items out of "Not proven yet" and keep the rest.** Set Status to "Accepted, built".
- [ ] **Step 4: Commit** `bench/bench_raster_tiles.py` and the ADR, with message `docs(adr): record ADR 0027 measurements on the built path`.
