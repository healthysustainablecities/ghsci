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
- Legacy grids: 1 km, or 100 m when the study region is under 25 km² (`legacy:874-890`); cells on multiples of the scale in the project CRS over the buffered region; lattice in EPSG:4326 over the region. Scale in every selector and file key.
- Earth Engine masks: each band's `img.mask()` is taken **before** legacy's region clip and written as a companion band (spec §6.1); the open route writes the emulation's unclipped mask the same way.
- Season: legacy's hottest four months from `MODIS/061/MOD11A1` over the five years before `year` (`legacy:1186-1300`): per month, `qualityMosaic('LST')` of images clipped to the region, `reduceRegion(mean)` at the grid scale, then the best four consecutive months. Under `legacy_ee` all twelve means in **one** `info` call. A season whose end is after today is refused (spec §5).
- Sources per method: spec §4 table. `legacy_ee`: `LANDSAT/LC08/C02/T1_L2` (LST, `legacy:1340-1388`), `LANDSAT/LC08/C02/T1_TOA` (albedo, `legacy:1389-1420`), `COPERNICUS/S2_SR_HARMONIZED` cloud < 90 over the buffered region's bounds (`legacy:1421-1470`). `legacy_open`: Planetary Computer Landsat 8, USGS TOA albedo with a credential else surface reflectance; Earth Search Sentinel-2 with QA60 from `MSK_CLASSI`.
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

---

### Task 1: Layers with several files

**Files:**
- Modify: `src/ghsci/imagery/layers.py` (`build_layer` :47-92, `layer_batch` :106, `Layer` :148-205)
- Modify callers: `src/ghsci/loaders/builtins/hot_season.py`, `src/ghsci/loaders/builtins/ndvi_year.py`
- Test: `tests/unit/test_imagery_layers.py`

**Interfaces:**
- Produces: `build_layer(ctx, *, namespace, key, tifs: tuple[str, ...], bands, grid, scene_ids, build, artifact_kind, producer, producer_version, input_manifest)` — `tif` becomes `tifs`; `build(dir)` writes every file; `meta.json` gains `"files": list(tifs)`. `layer_batch(..., tif=...)` keeps `path` = first file (so `api/layers_service.raster_file` and map tiles are unchanged) and adds `"paths": {Path(t).stem: str(root / t)}`. `Layer.file(name: str) -> Path` reads `meta["paths"][name]`. `grid` in meta may be a dict of grids: `{"cells": {...}, "lattice": {...}}` for two-grid layers (one-grid layers unchanged).

- [ ] **Step 1:** Tests: `test_a_layer_holds_several_files` (build with `tifs=("cells.tif","lattice.tif")`, assert both exist under the cached root, `meta["files"] == ["cells.tif","lattice.tif"]`, `Layer.from_upstream(...).file("lattice")` is the lattice path, `.path` is the cells path) and `test_one_file_layers_are_unchanged` (`tifs=("landsat.tif",)` → `meta["path"]` as today, `meta["paths"] == {"landsat": …}`).
- [ ] **Step 2:** Run `pytest tests/unit/test_imagery_layers.py -q` → FAIL (`unexpected keyword 'tifs'`).
- [ ] **Step 3:** Implement; update the two callers to `tifs=(f"{SENSOR}.tif",)` / ndvi's file.
- [ ] **Step 4:** Run the file plus `-k "hot_season or ndvi or green or layers"` → PASS.
- [ ] **Step 5:** Commit `refactor(imagery): a layer may hold several files`.

### Task 2: Legacy grids at both scales, as rasters

**Files:**
- Modify: `src/ghsci/imagery/legacy_heat.py` (`grids` :137, `_CELL_M`, `MIN_AREA_KM2`)
- Test: `tests/unit/test_imagery_legacy_heat.py`

**Interfaces:**
- Produces: `legacy_heat.scale_m(area_km2: float) -> float` (100.0 if `area_km2 < MIN_AREA_KM2` else 1000.0); `legacy_heat.grids(region, buffer, crs, scale_m: float = 1000.0) -> dict[str, Points]` (cells at `scale_m`, lattice at `DEGREE_KM * scale_m / 1000`); `legacy_heat.raster_grid(points: Points) -> Grid` (`imagery.grid.Grid` whose pixel centres are exactly `points`' centres). Every internal use of `_CELL_M` follows the grid's own `res`.

- [ ] **Step 1:** Tests: `test_small_region_gets_100m_grids` (`scale_m(24.9) == 100.0`, `scale_m(25.0) == 1000.0`; `grids(..., scale_m=100)["cells"].res == 100` and lattice res `== DEGREE_KM / 10`); `test_raster_grid_centres_are_the_points` (for both grids, centres from `raster_grid(p)` equal `p`'s coordinates to 1e-9). Existing 1 km tests stay green.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `tests/unit/test_imagery_legacy_heat.py tests/unit/test_imagery_legacy_heat_index.py tests/unit/test_heat_population.py` → PASS.
- [ ] **Step 5:** Commit `feat(heat): legacy grids at 1 km or 100 m, as rasters`.

### Task 3: Open route per sensor, written onto the two grids

**Files:**
- Modify: `src/ghsci/imagery/legacy_heat.py` (`imagery` :367 → two functions + writer)
- Test: `tests/unit/test_imagery_legacy_heat.py`

**Interfaces:**
- Produces: `landsat_season(items, grids, *, blocks=None, reads=MAX_READS, check=None, toa_items=None, resolve=None) -> tuple[dict[str, dict[str, ee_emulation.Layer]], dict[str, Any]]` (keys `lst`, `albedo`; `ee_emulation.Layer` = `(values, mask)` arrays, not `imagery.layers.Layer`); `sentinel2_season(items, grids, *, blocks=None, reads=MAX_READS, check=None) -> tuple[...]` (keys `ndvi`, `ndbi`); `imagery(...)` keeps its signature and returns the merge of both (its existing tests are the proof). `write_grids(layers: dict[str, dict[str, ee_emulation.Layer]], grids: dict[str, Points], dest: Path) -> list[str]` writes `cells.tif` and `lattice.tif`, float64, bands in order `[k, f"{k}_mask" for k in layers]`, NaN where no value, and returns the band names. `read_grids(layer: imagery.layers.Layer, keys: list[str]) -> dict[str, dict[str, ee_emulation.Layer]]` reads them back.
- Ruling for the executor: if the Landsat and Sentinel-2 halves of `imagery` share a thread pool for overlap (`_LINK_BOUND_READS`, `:431`), keep that pool inside each half; profile slice 1's Turin numbers once afterwards and record any change.

- [ ] **Step 1:** Tests: `test_per_sensor_seasons_equal_imagery` (on the synthetic scenes already used in the file: `landsat_season ∪ sentinel2_season == imagery` per key, grid, array, `np.testing.assert_array_equal`); `test_grids_round_trip` (`read_grids` of `write_grids` equals the input, NaN-aware, both grids, masks included).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run file → PASS; `make test-fast` → exit 0.
- [ ] **Step 5:** Commit `feat(heat): open legacy route per sensor, written on legacy's two grids`.

### Task 4: Earth Engine recipes (`imagery/heat_ee.py`)

**Files:**
- Create: `src/ghsci/imagery/heat_ee.py`
- Modify: `src/ghsci/imagery/green_ee.py` (make `_clear` public as `clear(image, mask)`, callers updated; heat imports it — spec §6.7 "QA60 imported from green_ee")
- Test: `tests/unit/test_imagery_heat_ee.py`; `tests/integration/test_heat_ee_live.py` (marked live; owner-triggered)

**Interfaces:**
- Produces (each a thin port of the cited legacy lines; `ee` objects built lazily after `earth_engine_client.connect()`):
  - `monthly_day_max(region_4326: Any, year: int, scale_m: float) -> list[float]` — `legacy:1186-1262`, twelve means, one `earth_engine_client.info` call; a month with no value raises `ValueError` naming it (as `modis.monthly_day_max` does).
  - `scene_ids(sensor: Literal["landsat_lst","landsat_toa","sentinel2"], window: tuple[str, str], bounds: tuple[float, float, float, float]) -> list[str]` — sorted ids, one `info` call each.
  - `build(sensor_layer: Literal["landsat","sentinel2"], window, bounds, ids: dict[str, list[str]], grids: dict[str, Grid], dest: Path) -> list[str]` — the mean composites of `legacy:1340-1470` restricted to the pinned ids, **unclipped**, bands value + `mask()` per input, `earth_engine_client.geotiff` once per grid into `cells.tif` / `lattice.tif`, same band order as `legacy_heat.write_grids`; returns band names.
  - `COLLECTIONS: dict[str, str]`, `RECIPE_VERSION = "heat-ee-1"`.
- Tests stub `earth_engine_client` (`connect`, `info`, `geotiff`) and record calls: `test_monthly_means_take_one_info_call`; `test_monthly_gap_names_the_month`; `test_build_writes_both_grids_with_mask_bands` (geotiff called twice with each grid's crs/transform/size; band names `["lst","lst_mask","albedo","albedo_mask"]` for Landsat); `test_scene_ids_are_sorted`. Recipe fidelity is proven live, not by stubs: `test_heat_ee_live.py::test_inputs_match_legacy[city]` runs `build` for a reference city and compares on legacy's cells with `legacy_reference` at 1e-4 (spec §6.9) — collected now, run in slice 4.

- [ ] **Step 1:** Write the unit tests + the live test file.
- [ ] **Step 2:** Run units → FAIL (`ModuleNotFoundError`). `pytest --collect-only tests/integration/test_heat_ee_live.py` → collects.
- [ ] **Step 3:** Implement, porting legacy line by line; cite the legacy lines in each docstring.
- [ ] **Step 4:** Run units → PASS; green's tests (`-k "green or ndvi"`) → PASS.
- [ ] **Step 5:** Commit `feat(heat): legacy's Earth Engine recipes for the season and the composites`.

### Task 5: The `heat_season` loader

**Files:**
- Create: `src/ghsci/loaders/builtins/heat_season.py`; `docs/architecture/specs/loaders/heat_season.md` (from `SPEC_TEMPLATE.md`)
- Modify: `src/ghsci/loaders/builtins/__init__.py` (export), `tests/unit/test_loader_spec_parity.py` (`BUILTIN_LOADERS`), `src/ghsci/orchestration/resolver/apply_provisioning.py` (upsert the `heat_season` feature type only, beside the `_LAYERS` loop :351; not in `_LAYERS`), `src/ghsci/loaders/pins.py` (`URBAN_HEAT_DATASETS` gains `"heat_season": "MODIS land surface temperature"`)
- Test: `tests/unit/test_heat_season_loader.py`; helpers in `tests/_support/sentinel2.py` (`HEAT_SEASON_TYPE_ID`, `run_heat_season(tmp_path, upstreams, **params)`)

**Interfaces:**
- Produces:
  - `HeatSeasonParams(BaseModel)`, `extra="forbid", frozen=True`: `feature_type_id: FeatureTypeId`, `year: int = Field(ge=2017, le=2100)`, `method: Literal["legacy_open","legacy_ee"]`, `region_record_ref: str = "project_region"`, injected `region_wkt: str | None = None`, `scale_m: float | None = None`, `cache_dir: str | None = None`.
  - `@source_loader(provider="derived", upstream_loaders=["region"], produces_feature_types=["heat_season"], required=False)` `class HeatSeasonLoader`, role `heat_season`.
  - `resolve_runtime_params`: region polygon (`_upstreams.region_polygon`) → `region_wkt` (EPSG:4326) and `scale_m = legacy_heat.scale_m(area_km2)`.
  - `source_selector(params) -> {"": tagged_digest("heat_season_v1", method, year, scale_m, region_wkt)}`.
  - `resolve_source_with_context(..., pinned)`: with a pin → return it (no MODIS/EE call). Without: monthly means (`legacy_open`: `modis.kept(cache_dir, region_m, simplified(region_m), metric_crs, year)`; `legacy_ee`: `heat_ee.monthly_day_max`), `start, end = modis.season(monthly, year)`, refuse `end > today.isoformat()` with `ValueError("legacy's hot season of {year} runs {start} to the day before {end}; it has not ended")`, return `ResolvedSource(source_key=selector, provider="earth_engine"|"stac", source_uri=…, identity_sha256=tagged_digest("heat_season", start, end, monthly), metadata={"window": [start, end], "monthly": monthly, "scale_m": scale_m})`.
  - `derive`: one sentinel `FeatureWrite` (no file, no `required_artifacts`), attributes `{"window": [start, end], "monthly": [...], "scale_m": …, "method": …}`.
  - `window_of(result: LoaderRunResult) -> tuple[str, str]` and `scale_of(result) -> float` read the sentinel; raise `ValueError` naming `heat_season` when absent.
- Metric CRS for `legacy_open`: `roi._geometry.resolve_metric_crs(region, None)` (the region's UTM), as the replica does.

- [ ] **Step 1:** Tests: `test_season_is_the_hottest_four_months` (stub `modis.kept` → monthly with a known best start; window matches `modis.season`); `test_ee_route_reads_monthly_from_earth_engine` (stub `heat_ee.monthly_day_max`; provider `earth_engine`); `test_pinned_season_reads_nothing` (pin given; stubs raise if called); `test_unfinished_season_is_refused` (today inside the window → `ValueError` with both dates); `test_selector_moves_with_method_year_scale_region`; `test_sentinel_carries_the_window` (`window_of(result) == (start, end)`); `test_no_season_feature_is_named` (`window_of` on a result without it raises naming `heat_season`).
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
  - `HotSeasonParams` gains `method: HeatMethod = "reviewed"`, `window: tuple[str, str] | None = None`, `legacy_scale_m: float | None = None`, `albedo_source: Literal["toa", "sr"] | None = None` (Landsat only meaningful; `legacy_ee` → `"toa"`; `legacy_open` → `"toa"` iff `DeploymentConfig().usgs.credentials()`).
  - Both loaders: `optional_upstream_loaders=["heat_season"]`.
  - `resolve_runtime_params`: under `reviewed` exactly today's behaviour; under a legacy method, `window`/`legacy_scale_m` from `upstreams["heat_season"]` when present, no CHELSA read, `albedo_source` set.
  - `_selector`: `reviewed` → today's digest unchanged; legacy → `tagged_digest("hot_season_source_legacy_v1", cls.TYPE, method, cls._catalogue(p), p.model_dump(include={"collection","max_scene_cloud_pct"}), p.year, list(window), legacy_scale_m, albedo_source, bounds)`.
  - `_source` under a legacy method: no window → `ValueError("<role> under <method> needs heat_season's window; heat_season did not run")`. `legacy_open`: Landsat 8 from `landsat.search` + `listed_by_usgs` + `missing_from_planetary` (+ `usgs.season_scenes` with a credential), metadata `{"scene_ids", "usgs_scene_ids", "albedo_source", "season": {...}}`; Sentinel-2 via `sentinel2.search` with cloud 90. `legacy_ee`: `heat_ee.scene_ids` per collection, provider `earth_engine`. A pin's scenes are checked still served (`require_held`), as today.
  - `derive` under a legacy method: grids from the region upstream (`legacy_heat.grids(region_m, buffer_m, crs, legacy_scale_m)`), then `build_layer(..., tifs=("cells.tif","lattice.tif"), key=canonical_digest({"recipe": "legacy-1" or heat_ee.RECIPE_VERSION, "method", "sensor", "scale_m", "window", "scenes", "albedo_source"}), build=…)` where build calls `write_grids(landsat_season(...))` / `heat_ee.build(...)`; meta records `method`, `grid` = both grids, `period` = window.
- Tests: `test_reviewed_selector_digest_is_unchanged` (a fixed `HotSeasonParams` → hard-coded hex digest computed on the base commit `21dd1870` before editing; this is the first thing written); `test_legacy_route_without_season_is_refused`; `test_selector_moves_with_method_scale_window_albedo`; `test_open_route_writes_two_grids` (synthetic scenes, `heat_season` upstream from Task 5's helper; layer `.file("cells")`/`.file("lattice")` exist, bands as Task 3); `test_ee_route_builds_from_pinned_ids` (stub `heat_ee`); `test_legacy_rerun_reuses_layer` (second run with the pin: no search, no build); `test_absent_usgs_credential_means_surface_reflectance`.

- [ ] **Step 1:** Write `test_reviewed_selector_digest_is_unchanged` first, compute its expected hex on the unmodified code, run → PASS (it guards the edit). Then the other tests.
- [ ] **Step 2:** Run → the new route tests FAIL.
- [ ] **Step 3:** Implement; update both specs.
- [ ] **Step 4:** Run both test files, `test_loader_spec_parity.py`, `-k "hot_season or urban_heat or green"`, `make test-fast` → PASS / exit 0.
- [ ] **Step 5:** Commit `feat(heat): legacy routes in the hot-season composites, open and Earth Engine`.

### Task 7: Gate harness

**Files:**
- Create: `src/ghsci/testing/legacy_runs.py` (layers part only; slice 3 adds the index)
- Modify: `src/ghsci/imagery/legacy_reference.py` (`REFERENCE_DIR` → default from env `GHSCI_LEGACY_REFERENCE_DIR`, falling back to the source checkout's `tests/fixtures/legacy_ee`; every public function already takes `reference_dir=` — slice-1 deferred minor)
- Test: `tests/unit/test_legacy_runs.py` (stubbed loaders); `tests/integration/test_heat_layers_live.py` (live; open route runs any time, `legacy_ee` only on the owner's word)

**Interfaces:**
- Produces: `run_layers(city: str, method: Literal["legacy_open","legacy_ee"], folder: Path, *, cache_dir: Path | None = None) -> LayerRun` with `LayerRun(results: dict[str, LoaderRunResult], seconds: dict[str, float], reused: dict[str, bool])`. Steps (branch `_project`, `legacy_runs.py:202-270`): `DeploymentConfig` with storage under `folder`; `DuckdbBackend`; project backend; `make_project_config(..., region=RegionFromWKT(legacy_reference.reference_region(city).wkt), buffer_m=1600, population=SourceSelection(loader="raster_grid_loader", preset="ghsl_ghs_pop_r2023a", params={}), osm=make_osm_source(), metric_crs=…)`; `resolve_apply_args(config, pb, population_cache_dir=…, cache_catalog_path=folder/"sources.sqlite", cache_enabled=True)`; register the `heat_season` source row (`register_or_get_source(slot_name="heat_season", provider="derived", storage_type="raster", integration_role="custom", loader="heat_season")`) and its params (`feature_type_id`, `year` = the city's legacy year from `MANIFEST.json`, `method`, `cache_dir`); set `method` in both composites' params; `LoaderRunner(..., cache_dir=…, cache_catalog_path=…).run([RegionLoader, RasterGridLoader, HeatSeasonLoader, LandsatHotSeasonLoader, S2HotSeasonLoader], …)`. `layer_values(run: LayerRun, city) -> pd.DataFrame` reads both layers on legacy's cells (`legacy_reference.legacy_cells`, `cell_keys`) for `lst`, `albedo`, `ndvi`, `ndbi`.
- Live test: `test_layers_match_legacy[city-method]` asserts per cell `|ours − legacy| ≤ 1e-4·max(1,|legacy|)` (spec §6.9 cell rule: both empty = match, one empty = mismatch) and `test_rerun_reuses[city-method]` (second `run_layers` on the same folder: every composite reused, seconds ≤ 60). Collected now; run in slice 4 (the open route may be run earlier as a smoke check).

- [ ] **Step 1:** Unit test `test_run_layers_runs_the_chain_through_the_runner` (stub the three heat loaders' network hooks; assert roles run in order and the `heat_season` source row exists) + live file.
- [ ] **Step 2:** Run unit → FAIL; live → collects.
- [ ] **Step 3:** Implement; `REFERENCE_DIR` change.
- [ ] **Step 4:** Unit → PASS; `make test-fast`, `make lint`, `make type-check` → exit 0.
- [ ] **Step 5:** Commit `feat(heat): gate harness runs the legacy layers through the real runner`.

### Task 8: Smoke run and slice review

- [ ] **Step 1:** Open route smoke (no Earth Engine): `pytest -m live tests/integration/test_heat_layers_live.py -k "lp and legacy_open"`, output to the workspace. Record pass/fail per input and seconds in the ledger; failures here are findings for slice 4, not blockers, unless the chain does not run.
- [ ] **Step 2:** Adversarial review of `git diff <slice-2 base>..HEAD` (fresh reviewer, most capable model), with this plan's Review Focus. Fix every critical and important finding test-first; repeat the review until it reports no critical finding. Minors to the ledger.
- [ ] **Step 3:** Report to the owner: goal → built / not built → recommendation; ask before any Earth Engine run.
