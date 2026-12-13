# Urban heat, slice 2: heat_season, the composites' legacy routes, two-grid layers, the gate harness — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `heat_season` loader and legacy routes (`legacy_open`, `legacy_ee`) in `landsat_hot_season` and `s2_hot_season` that write legacy's satellite inputs on legacy's two grids, pinned, plus a harness that runs them through the real `LoaderRunner` against legacy's seven reference runs. Production stays on `reviewed`, unchanged for users.

**Architecture:** `heat_season` is a fileless loader: its sentinel feature carries the window, and its pin is the window (spec §3, §5). The composites gain `method` (default `reviewed`) and an optional `window` filled from `heat_season` in `resolve_runtime_params`; under a legacy method they build two GeoTIFFs (cells, lattice), value and mask bands, through the same `build_layer` / `layer_batch` path green uses (spec §6.7). Earth Engine recipes live in `imagery/heat_ee.py`, ported from legacy's code line by line; open recipes are slice 1's `legacy_heat` split per sensor.

**Tech Stack:** Python 3.12, numpy, rasterio, earthengine-api (via `imagery/earth_engine_client.py`), pydantic v2, pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§3 Pipeline and Legacy's grid, §4 Sources, §5 Pins, §6.7, §6.9 harness, §7 slice 2). Slice 1 plan: `docs/superpowers/plans/2026-12-10-urban-heat-slice-1-port-and-profile.md` (done; its ledger in `.superpowers/sdd/`).

## Global Constraints

- Same branch `feat/heat-legacy-open-port`, worktree `.claude/worktrees/heat-legacy-open-port`, its own `.venv`. One PR after all slices (owner); after this slice, an adversarial review and fixes until it finds nothing critical.
- **No user-visible change.** The resolver never adds `heat_season` and never sets a composite's `method` (default `reviewed`); `heat_season` is NOT added to `apply_provisioning._LAYERS` (that feeds the Data page and asset graph, spec §6.6 = release). No setting, form field, i18n string, slug or `ProjectConfig` schema change.
- **`reviewed` selector digest unchanged**: `_selector` under `method="reviewed"` returns today's `tagged_digest("hot_season_source_v1", …)` byte for byte, and file names stay `landsat.tif` / `sentinel2.tif`. The reuse key may move (new params, new code); that is accepted (spec §5).
- Runner rule: every new param a resolver hook fills is `X | None = None` (runner validates at `runner.py:323` before `resolve_runtime_params` at `:339`).
- Legacy grids: 1 km, or 100 m when the study region's **planar area in the project's metric CRS** is under 25 km² (`legacy:871-890`); cells on multiples of the scale in that CRS (`crs_srid`, e.g. lp 5635, wlg 2193, tll 3301 — not UTM) over the buffered region; lattice in EPSG:4326 over the region. The legacy routes take `metric_crs: str | None = None` (filled by the resolver from `project_config.metric_crs.id`, by the harness from MANIFEST `srid`); CRS and scale go in every selector and file key.
- Earth Engine masks: each band's `img.mask()` is taken **before** legacy's region clip and written as a companion band (spec §6.1); the open route writes the emulation's unclipped mask the same way.
- Season: legacy's hottest four months from `MODIS/061/MOD11A1` over the five years before `year` (`legacy:1186-1300`): per month, `qualityMosaic('LST')` of images clipped to the region, `reduceRegion(mean)` at the grid scale (`guhvi_scale`: 100 m regions get a 100 m season, open route included), then the best four consecutive months. Under `legacy_ee` all twelve means in **one** `info` call. A season whose end is after today is refused (spec §5).
- Sources per method: spec §4 table. `legacy_ee`: `LANDSAT/LC08/C02/T1_L2` (LST, `legacy:1340-1388`), `LANDSAT/LC08/C02/T1_TOA` (albedo, `legacy:1389-1420`), `COPERNICUS/S2_SR_HARMONIZED` cloud < 90 over the buffered region's bounds (`legacy:1421-1470`). `legacy_open`: Planetary Computer Landsat 8, USGS TOA albedo with a credential else surface reflectance; Earth Search Sentinel-2 with QA60 from `MSK_CLASSI`.
- Legacy's Earth Engine geometry (`legacy:850-860`): dissolve (`geometry(1)`), `simplify(maxError=100)` of region and buffered region; MODIS filters and reduces over the simplified region and clips to the unsimplified one (`legacy:1206`, `1215-1232`); composites filter by `geometry_1600m.simplify(100).bounds()` (`legacy:1347`, `1392`, `1424`). `heat_ee` ports this construction; callers pass region and buffered region, never bounds.
- Earth Engine export, as `green_ee.build` (`green_ee.py:144-158`): value bands `unmask(NO_DATA)`, mask bands `.mask().unmask(0)`, all bands `.toFloat()`; `NO_DATA` → NaN after download, so EE and open files mean the same where there is no value.
- New params that only say where files live are named `fetch_cache_*` (in `_ingestion._EXECUTION_ONLY_PARAMS`, `_ingestion.py:67`), never in the reuse key.
- Earth Engine calls in tests are stubbed (`earth_engine_client` / `heat_ee` level, as `s2.fake_earth_engine` does for green). Live Earth Engine runs only on the owner's word.
- ADR 0025 (heat_season is a loader, reversing ADR 0022 decision 4; amends ADR 0024 decision 4) is written in slice 6 per the spec; until then the spec is the authority.
- Stage specific files; never `git add -A`; never stage `docs/architecture/METHODOLOGY_DECISIONS.md`. Loader specs change in the same commit as their loader (`test_loader_spec_parity.py`).
- Gates per task: targeted pytest; at task end `make lint`, `make type-check`, and from Task 4 on `make test-fast`, all with `PATH=$PWD/.venv/bin:$PATH`.

## Review Focus

1. A composite under a legacy method run without `heat_season` (absent or failed): must fail with a message naming `heat_season`, never fall back to CHELSA. → Task 6 `test_legacy_route_without_season_is_refused`.
2. A rerun with the same pins must not reread MODIS or scenes: `heat_season` with a pin returns it without any MODIS/EE call; composites reuse the layer. → Task 5 `test_pinned_season_reads_nothing`, Task 6 `test_legacy_rerun_reuses_layer`.
3. Switching method or scale must never reuse the other's pin or file. → Task 6 `test_selector_moves_with_method_scale_window_albedo`.
4. A 100 m region (< 25 km²) must get 100 m cells and a matching lattice, in file key and selector. → Task 2 `test_small_region_gets_100m_grids`, Task 6 selector test.
5. A season not yet over (today inside or before the window) is refused with the dates in the message. → Task 5 `test_unfinished_season_is_refused`.
6. A city whose metric CRS is not UTM must get legacy's squares. → Task 2 `test_cells_sit_on_the_metric_crs`.
7. Existing `reviewed` projects must not recompute after deploy (layer feature attributes unchanged). → Task 1 `test_one_file_layers_are_unchanged`.

---

### Task 1: Layers with several files

**Files:**
- Modify: `src/ghsci/imagery/layers.py` (`build_layer` :47-92, `layer_batch` :106, `Layer` :148-205)
- Modify callers: `src/ghsci/loaders/builtins/hot_season.py`, `src/ghsci/loaders/builtins/ndvi_year.py`
- Test: `tests/unit/test_imagery_layers.py`

**Interfaces:**
- Produces: `build_layer(ctx, *, namespace, key, tifs: tuple[str, ...], bands, grid, scene_ids, build, artifact_kind, producer, producer_version, input_manifest)` — `tif` becomes `tifs`; `build(dir)` writes every file; all go in `get_or_build_cached`'s file list and `required_artifacts`. `layer_batch(..., tifs=...)` keeps `path` = first file (map tiles unchanged). **No new key in `meta.json` or the feature's attributes** (they feed downstream reuse keys, `layers.py:122-137`; a new key would recompute greenness and urban_heat for every project). `Layer.file(name: str) -> Path` = `Path(meta["path"]).parent / f"{name}.tif"`. Two-grid layers store `grid` as `{"cells": {...}, "lattice": {...}}`; one-grid layers unchanged.

- [ ] **Step 1:** Tests: `test_a_layer_holds_several_files` (build with `tifs=("cells.tif","lattice.tif")`, assert both exist under the cached root, both in `required_artifacts`, `Layer.from_upstream(...).file("lattice")` is the lattice path, `.path` is the cells path) and `test_one_file_layers_are_unchanged` (`tifs=("landsat.tif",)` → the sentinel feature's `attributes_json` equals, key for key, the one the base code writes for the same input — capture it before editing).
- [ ] **Step 2:** Run `pytest tests/unit/test_imagery_layers.py -q` → FAIL (`unexpected keyword 'tifs'`).
- [ ] **Step 3:** Implement; update the two callers to `tifs=(f"{SENSOR}.tif",)` / ndvi's file.
- [ ] **Step 4:** Run the file plus `-k "hot_season or ndvi or green or layers"` → PASS.
- [ ] **Step 5:** Commit `refactor(imagery): a layer may hold several files`.

### Task 2: Legacy grids at both scales, as rasters

**Files:**
- Modify: `src/ghsci/imagery/legacy_heat.py` (`grids` :137, `_CELL_M`, `MIN_AREA_KM2`)
- Test: `tests/unit/test_imagery_legacy_heat.py`

**Interfaces:**
- Produces: `legacy_heat.scale_m(region_metric: BaseGeometry) -> float` (100.0 if planar `area / 1e6 < MIN_AREA_KM2` else 1000.0; the caller projects to the project's metric CRS); `legacy_heat.grids(region, buffer, crs, scale_m: float = 1000.0) -> dict[str, Points]` (cells at `scale_m`, lattice at `DEGREE_KM * scale_m / 1000`); `legacy_heat.raster_grid(points: Points) -> Grid` (`imagery.grid.Grid` whose pixel centres are exactly `points`' centres). Every internal use of `_CELL_M` follows the grid's own `res`.

- [ ] **Step 1:** Tests: `test_cells_sit_on_the_metric_crs` (region in EPSG:5635: every cell centre minus half the scale is a multiple of the scale in 5635 coordinates); `test_small_region_gets_100m_grids` (a 24.9 km² square → 100.0, a 25.0 km² square → 1000.0; `grids(..., scale_m=100)["cells"].res == 100` and lattice res `== DEGREE_KM / 10`); `test_raster_grid_centres_are_the_points` (for both grids, centres from `raster_grid(p)` equal `p`'s coordinates to 1e-9). Existing 1 km tests stay green.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `tests/unit/test_imagery_legacy_heat.py tests/unit/test_imagery_legacy_heat_index.py tests/unit/test_heat_population.py` → PASS.
- [ ] **Step 5:** Commit `feat(heat): legacy grids at 1 km or 100 m, as rasters`.

### Task 3: Open route per sensor, written onto the two grids

**Files:**
- Modify: `src/ghsci/imagery/legacy_heat.py` (`imagery` :367 → two functions + writer)
- Test: `tests/unit/test_imagery_legacy_heat.py`

**Interfaces:**
- Produces: `landsat_season(items, grids, *, blocks=None, reads=MAX_READS, check=None, toa_items=None, resolve=None) -> tuple[dict[str, dict[str, ee_emulation.Layer]], dict[str, Any]]` (keys `lst`, `albedo`; `ee_emulation.Layer` = `(values, mask)` arrays, not `imagery.layers.Layer`); `sentinel2_season(items, grids, *, blocks=None, reads=MAX_READS, check=None) -> tuple[...]` (keys `ndvi`, `ndbi`); `imagery(...)` is deleted if only tests and the slice-1 live checks call it (they move to the halves); otherwise it stays as the merge. `write_grids(layers: dict[str, dict[str, ee_emulation.Layer]], grids: dict[str, Points], dest: Path) -> list[str]` writes `cells.tif` and `lattice.tif`, float64, bands in order `[k, f"{k}_mask" for k in layers]`, NaN where no value, and returns the band names. `read_grids(layer: imagery.layers.Layer, keys: list[str]) -> dict[str, dict[str, ee_emulation.Layer]]` reads them back.
- Ruling for the executor: splitting loses the overlap of USGS link waits with Sentinel-2 reads (`_LINK_BOUND_READS`, `:431`); keep each half's own pool, and Task 8 times the open route with a USGS credential to see the cost.

- [ ] **Step 0:** Before editing, save today's `imagery(...)` output on the file's synthetic scenes to `tests/fixtures/legacy_heat_imagery.npz` (a short script in the test module's `__main__`, run once, committed with the task).
- [ ] **Step 1:** Tests: `test_per_sensor_seasons_match_saved_output` (`landsat_season` and `sentinel2_season` on the same scenes equal the saved arrays per key, grid, array, `np.testing.assert_array_equal`); `test_grids_round_trip` (`read_grids` of `write_grids` equals the input, NaN-aware, both grids, masks included).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run file → PASS; `make test-fast` → exit 0.
- [ ] **Step 5:** Commit `feat(heat): open legacy route per sensor, written on legacy's two grids`.

### Task 4: Earth Engine recipes (`imagery/heat_ee.py`)

**Files:**
- Create: `src/ghsci/imagery/heat_ee.py`
- Modify: `src/ghsci/imagery/green_ee.py` (make `_clear` public as `clear(image, mask)`, callers updated; heat imports it — spec §6.7 "QA60 imported from green_ee")
- Test: `tests/unit/test_imagery_heat_ee.py`

**Interfaces:**
- Produces (each a thin port of the cited legacy lines; `ee` objects built lazily after `earth_engine_client.connect()`):
  - `geometries(region_4326: BaseGeometry, buffered_4326: BaseGeometry) -> Geometries` — legacy's construction (`legacy:850-860`): region, simplified region, simplified buffered bounds. Every function below takes `Geometries`.
  - `monthly_day_max(g: Geometries, year: int, scale_m: float) -> list[float]` — `legacy:1186-1262`, twelve means, one `earth_engine_client.info` call; a month with no value raises `ValueError` naming it (as `modis.monthly_day_max` does; legacy skips it — listed for the method review).
  - `scene_ids(sensor: Literal["landsat_lst","landsat_toa","sentinel2"], window: tuple[str, str], g: Geometries) -> list[str]` — sorted ids, one `info` call each.
  - `held(sensor, window, g, ids: list[str]) -> list[str]` — the pinned ids Earth Engine still serves (for `pins.require_held`, as `green_ee.images_by_product_id` serves green).
  - `build(sensor_layer: Literal["landsat","sentinel2"], window, g: Geometries, ids: dict[str, list[str]], grids: dict[str, Grid], dest: Path) -> list[str]` — the mean composites of `legacy:1340-1470` restricted to the pinned ids, **unclipped**, bands value + mask per input exported as the Global Constraints say, `earth_engine_client.geotiff` once per grid into `cells.tif` / `lattice.tif`, same band order as `legacy_heat.write_grids`; returns band names.
  - `COLLECTIONS: dict[str, str]`, `RECIPE_VERSION = "heat-ee-1"`.
- Tests stub `earth_engine_client` (`connect`, `info`, `geotiff`) and record calls: `test_monthly_means_take_one_info_call`; `test_monthly_gap_names_the_month`; `test_build_writes_both_grids_with_mask_bands` (geotiff called twice with each grid's crs/transform/size; band names `["lst","lst_mask","albedo","albedo_mask"]` for Landsat); `test_scene_ids_are_sorted`; `test_withdrawn_id_is_not_held`; `test_export_marks_no_value_as_nan` (stubbed `geotiff` writes `NO_DATA` in a pixel → the written file has NaN there and mask 0); `test_geometries_simplify_by_100m` (stub `ee.Geometry` records `simplify(maxError=100)` on both and `bounds()` on the buffered one). Recipe fidelity is proven live by Task 7's `legacy_ee` gate, not by stubs.

- [ ] **Step 1:** Write the unit tests.
- [ ] **Step 2:** Run → FAIL (`ModuleNotFoundError`).
- [ ] **Step 3:** Implement, porting legacy line by line; cite the legacy lines in each docstring.
- [ ] **Step 4:** Run units → PASS; green's tests (`-k "green or ndvi"`) → PASS.
- [ ] **Step 5:** Commit `feat(heat): legacy's Earth Engine recipes for the season and the composites`.

### Task 5: The `heat_season` loader

**Files:**
- Create: `src/ghsci/loaders/builtins/heat_season.py`; `docs/architecture/specs/loaders/heat_season.md` (from `SPEC_TEMPLATE.md`)
- Modify: `src/ghsci/loaders/builtins/__init__.py` (export), `tests/unit/test_loader_spec_parity.py` (`BUILTIN_LOADERS`), `src/ghsci/orchestration/resolver/apply_provisioning.py` (upsert the `heat_season` feature type only, beside the `_LAYERS` loop :351; not in `_LAYERS`), `src/ghsci/loaders/pins.py` (`_ROLE_DATASETS` gains `"heat_season": "MODIS land surface temperature"`; `URBAN_HEAT_DATASETS` is read only for role `urban_heat`, `pins.py:29-31`), `src/ghsci/imagery/modis.py` (`monthly_day_max` and `kept` take `scale_m: float = 1000.0`, replacing `_PIXEL_M`; scale enters `kept`'s cache key)
- Test: `tests/unit/test_heat_season_loader.py`; helpers in `tests/_support/sentinel2.py` (`HEAT_SEASON_TYPE_ID`, `run_heat_season(tmp_path, upstreams, **params)`)

**Interfaces:**
- Produces:
  - `HeatSeasonParams(BaseModel)`, `extra="forbid", frozen=True`: `feature_type_id: FeatureTypeId`, `year: int = Field(ge=2017, le=2100)`, `method: Literal["legacy_open","legacy_ee"]`, `metric_crs: str`, `region_record_ref: str = "project_region"`, injected `region_wkt: str | None = None`, `buffered_wkt: str | None = None`, `scale_m: float | None = None`, `fetch_cache_dir: str | None = None`, `fetch_cache_catalog_path: str | None = None`, `fetch_cache_enabled: bool = True`.
  - `@source_loader(...)` with every kwarg `decorator.py:240-246` requires (`provider="derived"`, `integration_role`, `standardized_contract`, `transformation_steps`, `parameters=HeatSeasonParams`, `upstream_loaders=["region"]`, `produces_feature_types=["heat_season"]`, `required=False`), mirroring `hot_season.py`'s; `class HeatSeasonLoader`, role `heat_season`.
  - `resolve_runtime_params`: region and buffered region (`_upstreams.region_polygon`, both refs) → `region_wkt`, `buffered_wkt` (EPSG:4326) and `scale_m = legacy_heat.scale_m(region in metric_crs)`.
  - `source_selector(params) -> {"": tagged_digest("heat_season_v1", method, year, metric_crs, scale_m, region_wkt)}`.
  - `resolve_source_with_context(..., pinned)`: with a pin → return it (no MODIS/EE call). Without: monthly means (`legacy_open`: `modis.kept(fetch_cache_dir, region_m, simplified(region_m), metric_crs, year, scale_m=scale_m)`; `legacy_ee`: `heat_ee.monthly_day_max(heat_ee.geometries(region, buffered), year, scale_m)`), `start, end = modis.season(monthly, year)`, refuse `end > today.isoformat()` with `ValueError("legacy's hot season of {year} runs {start} to the day before {end}; it has not ended")`, return `ResolvedSource(source_key=selector, provider="earth_engine"|"stac", source_uri=…, identity_sha256=tagged_digest("heat_season", start, end, monthly), metadata={"window": [start, end], "monthly": monthly, "scale_m": scale_m})`.
  - `derive`: one sentinel `FeatureWrite` (no file, no `required_artifacts`), attributes `{"window": [start, end], "monthly": [...], "scale_m": …, "method": …}`.
  - `window_of(result: LoaderRunResult) -> tuple[str, str]` and `scale_of(result) -> float` read the sentinel; raise `ValueError` naming `heat_season` when absent.

- [ ] **Step 1:** Tests: `test_season_is_the_hottest_four_months` (stub `modis.kept` → monthly with a known best start; window matches `modis.season`); `test_ee_route_reads_monthly_from_earth_engine` (stub `heat_ee.monthly_day_max`; provider `earth_engine`); `test_pinned_season_reads_nothing` (pin given; stubs raise if called); `test_unfinished_season_is_refused` (today inside the window → `ValueError` with both dates); `test_selector_moves_with_method_year_crs_scale_region`; `test_small_region_season_reads_modis_at_100m` (stubbed `modis.kept` receives `scale_m=100.0`); `test_sentinel_carries_the_window` (`window_of(result) == (start, end)`); `test_no_season_feature_is_named` (`window_of` on a result without it raises naming `heat_season`).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement loader, spec, provisioning type, pins entry. **Step 4:** Run the file + `tests/unit/test_loader_spec_parity.py` + `make test-fast` → PASS / exit 0.
- [ ] **Step 5:** Commit `feat(heat): heat_season loader — legacy's hottest four months, pinned`.

### Task 6: Legacy routes in the composites

**Files:**
- Modify: `src/ghsci/loaders/builtins/hot_season.py`; specs `docs/architecture/specs/loaders/landsat_hot_season.md`, `s2_hot_season.md`
- Test: `tests/unit/test_hot_season_layers.py` (adjust `:413` for the new optional upstream), new `tests/unit/test_hot_season_legacy_routes.py`

**Interfaces:**
- Consumes: Task 1 `tifs`/`Layer.file`; Task 2 `grids`, `raster_grid`; Task 3 `landsat_season`, `sentinel2_season`, `write_grids`; Task 4 `heat_ee.scene_ids`, `heat_ee.build`; Task 5 `window_of`, `scale_of`.
- Produces:
  - `HeatMethod = Literal["reviewed", "legacy_open", "legacy_ee"]` in `hot_season.py`.
  - `HotSeasonParams` gains `method: HeatMethod = "reviewed"`, `metric_crs: str | None = None`, `window: tuple[str, str] | None = None`, `legacy_scale_m: float | None = None`, `albedo_source: Literal["toa", "sr"] | None = None` (Landsat only; always `None` for Sentinel-2; `legacy_ee` → `"toa"`; `legacy_open` → `"toa"` iff `DeploymentConfig().usgs.credentials()`).
  - Both loaders: `optional_upstream_loaders=["heat_season"]`.
  - `resolve_runtime_params`: under `reviewed` exactly today's behaviour; under a legacy method, `window`/`legacy_scale_m` from `upstreams["heat_season"]`, no CHELSA read, `albedo_source` set. **Refusal lives here** (the runner calls `source_selector` before `resolve_source_with_context`, `runner.py:875-877`): a legacy method without `heat_season` in `upstreams`, or without `metric_crs`, raises `ValueError("<role> under <method> needs heat_season's window; heat_season did not run")`.
  - `_selector`: `reviewed` → today's digest unchanged; legacy → `tagged_digest("hot_season_source_legacy_v1", cls.TYPE, method, cls._catalogue(p), p.model_dump(include={"collection","max_scene_cloud_pct"}), p.year, list(window), metric_crs, legacy_scale_m, albedo_source, bounds)`.
  - `_source` under a legacy method: `legacy_open`: Landsat 8 from `landsat.search` + `listed_by_usgs` + `missing_from_planetary` (+ `usgs.season_scenes` with a credential), metadata `{"scene_ids", "usgs_scene_ids", "albedo_source", "season": {...}}`; Sentinel-2 via `sentinel2.search` with cloud 90. `legacy_ee`: `heat_ee.scene_ids` per collection, provider `earth_engine`. A pin's scenes are checked still served with `require_held` — STAC as today, `heat_ee.held` under `legacy_ee`.
  - `derive` under a legacy method: grids from the region upstream (`legacy_heat.grids(region_m, buffer_m, crs, legacy_scale_m)`), then `build_layer(..., tifs=("cells.tif","lattice.tif"), key=canonical_digest({"recipe": "legacy-1" or heat_ee.RECIPE_VERSION, "method", "sensor", "metric_crs", "scale_m", "window", "scenes", "albedo_source"}), build=…)` where build calls `write_grids(landsat_season(...))` / `heat_ee.build(...)`; meta records `method`, `grid` = both grids, `period` = window.
- Tests: `test_reviewed_selector_digest_is_unchanged` (a fixed `HotSeasonParams` → hard-coded hex digest computed on HEAD before Task 6's first edit; this is the first thing written); `test_legacy_route_without_season_is_refused`; `test_selector_moves_with_method_crs_scale_window_albedo`; `test_s2_selector_ignores_usgs_credential`; `test_open_route_writes_two_grids` (synthetic scenes, `heat_season` upstream from Task 5's helper; layer `.file("cells")`/`.file("lattice")` exist, bands as Task 3); `test_ee_route_builds_from_pinned_ids` (stub `heat_ee`); `test_legacy_rerun_reuses_layer` (second run with the pin: no search, no build); `test_absent_usgs_credential_means_surface_reflectance`.

- [ ] **Step 1:** Write `test_reviewed_selector_digest_is_unchanged` first, compute its expected hex on the unmodified code, run → PASS (it guards the edit). Then the other tests.
- [ ] **Step 2:** Run → the new route tests FAIL.
- [ ] **Step 3:** Implement; update both specs.
- [ ] **Step 4:** Run both test files, `test_loader_spec_parity.py`, `-k "hot_season or urban_heat or green"`, `make test-fast` → PASS / exit 0.
- [ ] **Step 5:** Commit `feat(heat): legacy routes in the hot-season composites, open and Earth Engine`.

### Task 7: Gate harness

**Files:**
- Create: `src/ghsci/testing/legacy_runs.py` (layers part only; slice 3 adds the index)
- Modify: `src/ghsci/imagery/legacy_reference.py` (`REFERENCE_DIR` → `reference_dir()` read lazily from env `GHSCI_LEGACY_REFERENCE_DIR`, falling back to the source checkout's `tests/fixtures/legacy_ee`; `REFERENCE_CITIES` likewise lazy, since it is computed at import today (`legacy_reference.py:81`); every public function already takes `reference_dir=` — slice-1 deferred minor)
- Test: `tests/unit/test_legacy_runs.py` (stubbed loaders); `tests/integration/test_heat_layers_live.py` (live; open route runs any time, `legacy_ee` only on the owner's word; the only live comparison of the layers)

**Interfaces:**
- Produces: `run_layers(city: str, method: Literal["legacy_open","legacy_ee"], folder: Path, *, cache_dir: Path | None = None) -> LayerRun` with `LayerRun(results: dict[str, LoaderRunResult], seconds: dict[str, float], reused: dict[str, bool])`. Steps (branch `_project`, `legacy_runs.py:202-270`, made rerunnable): `DeploymentConfig` with storage under `folder`; `DuckdbBackend`; project id **stable** = `uuid5(NAMESPACE_URL, f"ghsci-legacy/{city}/{method}")`, its DB reopened on every call; `make_project_config(..., region=RegionFromWKT(legacy_reference.reference_region(city).wkt), buffer_m=1600, population=SourceSelection(loader="raster_grid_loader", preset="ghsl_ghs_pop_r2023a", params={}), osm=make_osm_source(), metric_crs=CRSReference(id=f"EPSG:{srid}"))` with `srid` from MANIFEST; `resolve_apply_args(config, pb, cache_catalog_path=folder/"sources.sqlite", cache_enabled=True)`; `heat_season` feature type via `pb.feature_type.upsert_feature_type(type_slug="heat_season", name="Heat season", geometry_family="polygon")` and source row via `register_or_get_source(slot_name="heat_season", provider="derived", storage_type="raster", integration_role="custom", loader="heat_season", upstream_version=None, citation={"title": "MODIS MOD11A1 v6.1", "attribution": "NASA LP DAAC", "license": "public domain"})`, added to `args.sources["heat_season"]`; params (`feature_type_id`, `year = int(MANIFEST hot_season[0][:4])`, `method`, `metric_crs`, `fetch_cache_*`); `method` and `metric_crs` set in both composites' params; `LoaderRunner(..., cache_dir=folder/"cache", cache_catalog_path=…, artifact_dir=folder/"artifacts").run([RegionLoader, HeatSeasonLoader, LandsatHotSeasonLoader, S2HotSeasonLoader], …)`. No `RasterGridLoader` (it downloads population in `resolve_runtime_params`; slice 3 adds it). `layer_values(run: LayerRun, city) -> pd.DataFrame` reads both layers on legacy's cells (`legacy_reference.legacy_cells`, `cell_keys`) for `lst`, `albedo`, `ndvi`, `ndbi`.
- Live test: `test_season_is_legacys[city-method]` (`window_of(heat_season) == tuple(MANIFEST hot_season)`, exact); `test_layers_match_legacy[city-method]` asserts per cell `|ours − legacy| ≤ 1e-4·max(1,|legacy|)` (spec §6.9 cell rule: both empty = match, one empty = mismatch) and `test_rerun_reuses[city-method]` (second `run_layers` on the same folder: every composite reused, seconds ≤ 60). Collected now; run in slice 4 (the open route may be run earlier as a smoke check).

- [ ] **Step 1:** Unit tests `test_run_layers_runs_the_chain_through_the_runner` (stub the three heat loaders' network hooks; assert roles run in order and the `heat_season` source row exists) and `test_second_run_reuses_everything` (same folder twice: second run's `reused` all true, the stubs not called again) + live file.
- [ ] **Step 2:** Run unit → FAIL; live → collects.
- [ ] **Step 3:** Implement; `REFERENCE_DIR` change.
- [ ] **Step 4:** Unit → PASS; `make test-fast`, `make lint`, `make type-check` → exit 0.
- [ ] **Step 5:** Commit `feat(heat): gate harness runs the legacy layers through the real runner`.

### Task 8: Smoke run and slice review

- [ ] **Step 1:** Open route smoke (no Earth Engine): `pytest -m live tests/integration/test_heat_layers_live.py -k "lp and legacy_open"`, output to the workspace. Record pass/fail per input and seconds in the ledger; failures here are findings for slice 4, not blockers, unless the chain does not run. If a USGS credential is available, time Turin's open route with it (the cost of Task 3's split).
- [ ] **Step 1b:** Find when legacy's reference runs were made (MANIFEST `reference`, the run folders' dates). wlg's season ends 2026-03-01: if legacy ran before that, its composites used part of the season, and wlg's gap is expected; record it for slice 4.
- [ ] **Step 2:** Adversarial review of `git diff <slice-2 base>..HEAD` (fresh reviewer, most capable model), with this plan's Review Focus. Fix every critical and important finding test-first; repeat the review until it reports no critical finding. Minors to the ledger.
- [ ] **Step 3:** Report to the owner: goal → built / not built → recommendation; ask before any Earth Engine run.
