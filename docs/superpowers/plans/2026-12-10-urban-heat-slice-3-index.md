# Urban heat, slice 3: legacy's index in the heat loader, its own inputs on both routes, the harness's index — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `UrbanHeatLoader` gains the legacy methods (`legacy_open`, `legacy_ee`): it reads slice 2's season and two-grid composites, gathers heat's other inputs (climate zone, ages, deprivation, land share) on both routes, runs legacy's arithmetic (`legacy_heat_index.index`) on legacy's grids and writes the inputs and legacy's results on the project's cells. The harness runs the whole chain and compares the index with legacy's seven runs. Production stays on `reviewed`, unchanged for users.

**Architecture:** One module, `imagery/heat_inputs.py`, gathers the non-layer inputs per route (spec §3): open from slice 1's readers (`legacy_heat_inputs`, `_age_structure` + `_heat_population`, `_grdi`, OSM water polygons), Earth Engine from new `heat_ee` recipes exported onto the same two grids. The loader's legacy path lives in `loaders/builtins/_urban_heat_legacy.py` (as `_hot_season_legacy.py` does for the composites): `legacy_run` (inputs + index on legacy's grids) and `derive` (onto project cells, coverage-weighted mean, majority for class and zone), ported from the replica branch's file of the same name. Input ranges except population come from Earth Engine in one `info` call under `legacy_ee` (spec §6.1).

**Tech Stack:** Python 3.12, numpy, shapely 2, rasterio, geopandas, earthengine-api (via `imagery/earth_engine_client.py`), pydantic v2, pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§3, §4, §5 heat's own inputs, §6.1, §6.3, §6.8 save, §6.9, §7 slice 3). Slice 2 plan and ledger: `docs/superpowers/plans/2026-12-10-urban-heat-slice-2-layers-and-harness.md`, `.superpowers/sdd/2026-12-10-urban-heat-slice-2-layers-and-harness/progress.md` (rulings and deferred minors there bind this slice). Replica sources to port from (branch `feat/heat-legacy-replica`, read with `git show`): `src/ghsci/loaders/builtins/_urban_heat_legacy.py`, `src/ghsci/testing/legacy_runs.py` (`run_heat`, `loader_context`, `known_causes`), `tests/integration/test_legacy_heat_index_live.py`, `testing/urban_heat_vulnerability_index.ipynb`, `testing/README.md`.

## Global Constraints

- Same branch `feat/heat-legacy-open-port`, worktree `.claude/worktrees/heat-legacy-open-port`, its own `.venv`. One PR after all slices (owner); after this slice an adversarial review and fixes until it finds nothing critical.
- **No user-visible change.** The resolver never sets `urban_heat.method` (default `reviewed`) and never adds `heat_season`; no setting, form field, i18n string, slug, kernel or `ProjectConfig` change. Kernels keep reading today's keys; the legacy result keys (below) are written but published only at the release (spec §6.4, slice 5).
- **`reviewed` unchanged:** `UrbanHeatLoader.source_selector` under `reviewed` returns today's digests byte for byte (a test pins them, written first, values computed on the slice base); `reviewed`'s `derive` output is unchanged (its existing tests stay green untouched).
- Runner rule: every param a resolver hook fills is `X | None = None` (`runner.py:323` validates before `resolve_runtime_params` at `:339`).
- Legacy's grids come from `legacy_heat.grids(region_m, buffer_m, metric_crs, scale_m)` with `scale_m = heat_season`'s (`_layer_roles.scale_of`); the composites' files were written on the same grids, and the loader **checks** `legacy_heat.raster_grid(points[name]).__dict__ == layer.meta["grid"][name]` for both layers and both grids, else `ValueError` naming the layer (a drift is a bug, never silently resampled).
- Masks under `legacy_ee`: each input's `img.mask()` is taken before legacy's region clip and exported as a companion band (spec §6.1), as `heat_ee.build` does; no clip is applied before export.
- Population is the project's `raster_grid` on both routes (`_heat_population.density_on`); its range is computed locally (spec §6.1 table).
- Pins (spec §5): under the legacy methods every source part's selector holds `method` and `scale_m`; Earth Engine assets pinned by `ee.data.getAsset(...)["updateTime"]`, the LCZ and WorldPop collections by the sorted list of image ids over the buffered region; OSM water polygons by the Tier-1 download's identity. A pin no longer matched fails with `SourcePinUnavailable` naming the dataset (`URBAN_HEAT_DATASETS` gains `heat_assets`, `water`).
- Credentials (Earth Engine, USGS, Earthdata) are read server-side only, never logged, never in params, details or pins.
- Earth Engine calls in tests are stubbed at `heat_ee` / `earth_engine_client`; live Earth Engine only on the owner's word (`GHSCI_EE_TESTS=1`).
- Parity = `|ours − legacy| ≤ 1e-4 · max(1, |legacy|)` per cell, legacy's cells only (spec §6.9; slice-2 ruling: compare on `guhvi_guhvi`'s cells).
- Stage specific files; never `git add -A`; never stage `docs/architecture/METHODOLOGY_DECISIONS.md`. Loader specs change in the same commit as their loader (`test_loader_spec_parity.py`).
- Gates per task: targeted pytest; at task end `make lint`, `make type-check`, `make test-fast`, all with `PATH=$PWD/.venv/bin:$PATH`. New third-party imports inside functions go in `orchestration/preload.PRELOAD` or move to module top (`test_imports_and_threads.py`).

## Review Focus

1. A legacy run whose composites were built for another window or grid than `heat_season`'s now (stale layer, edited buffer): must refuse with the layer named, never mix grids. → Task 4 `test_layers_on_another_grid_are_refused`, `test_layers_of_another_season_are_refused`.
2. A deployment without GRDI, or a region WorldPop does not cover, under `legacy_open`: the run writes the inputs it has, no adaptive capability, no index or class, retires those keys, and says why in details (legacy writes no index without deprivation). → Task 1 `test_missing_inputs_are_left_out`, Task 4 `test_without_deprivation_no_index_is_written`.
3. Switching `urban_heat.method` between `reviewed` and a legacy one must not leave the other method's result keys current. → Task 4 `test_reviewed_retires_legacy_results` and `test_legacy_retires_reviewed_only_keys`.
4. A rerun with the same pins reads no Earth Engine asset, no collection and no download again (heat's own inputs are pinned). → Task 4 `test_pinned_inputs_read_nothing`; harness Task 5 `test_second_run_reuses_everything`.
5. A region outside the measured range (under 25 km², north of 59.6° N, before 2025, across a 60° seam, buffer other than 1,600 m) runs and says "not checked against legacy" with the reason; no text tells the user to use `reviewed`. → Task 4 `test_outside_the_measured_range_runs_and_says_so`.

---

### Task 1: `heat_inputs.py`, open route

**Files:**
- Create: `src/ghsci/imagery/heat_inputs.py`
- Modify: `src/ghsci/loaders/builtins/_legacy_heat_files.py` (water polygons' identity for the pin)
- Test: `tests/unit/test_heat_inputs.py`

**Interfaces:**
- Consumes: `legacy_heat_inputs.zone_rank(grids, region_lon)`, `.deprivation(files, grids)`, `.land_share(water, cells, region_m, simplified_m)`; `_heat_population.age_on(bands, profile, grids)`; `ee_emulation.simplified`, `Points`, `Layer`.
- Produces:
  - `@dataclass(frozen=True) class Inputs: layers: dict[str, dict[str, Layer]]; land: np.ndarray; ranges: dict[str, tuple[float, float] | None] | None; details: dict[str, Any]` — `layers` keyed by `legacy_heat_index.INPUTS` keys (`lcz`, `popv`, `cdr`, `shdi`, `imr`), each `{"cells": Layer, "lattice": Layer}`; `land` 0-100 on cells; `ranges` `None` on the open route.
  - `open_inputs(grids: dict[str, Points], region_m: Any, region_lon: float, *, ages: tuple[np.ndarray, dict[str, Any]] | None, grdi: dict[str, Path] | None, water: str) -> Inputs` — `details` gains `{"lcz": "zenodo", "ages": "worldpop_r2025a" | None, "grdi": bool, "land_share": "osm_water_polygons"}`; a missing input is absent from `layers` (never NaN-filled).
  - `_legacy_heat_files.water_identity(ctx) -> tuple[str, str]` → `(path, identity_sha256)` of the Tier-1 download (identity = `tagged_digest("osm_water_polygons", downloaded_on, sha256 of the zip)`).

- [ ] **Step 1:** Tests: `test_open_inputs_gather_every_input` (stub `zone_rank`/`deprivation`/`age_on` with constant layers, a one-polygon water GeoJSON over half of one cell: keys `{"lcz","popv","cdr","shdi","imr"}`, that cell's `land == 50.0 ± 1e-9`, the others 100.0); `test_missing_inputs_are_left_out` (`ages=None, grdi=None` → keys `{"lcz"}`, `details["ages"] is None`, `details["grdi"] is False`); `test_water_identity_names_the_download` (stub download; same bytes same identity, other bytes other).
- [ ] **Step 2:** Run → FAIL (module missing).
- [ ] **Step 3:** Implement. No network in `open_inputs`: callers pass files.
- [ ] **Step 4:** Run → PASS; gates.
- [ ] **Step 5:** Commit `feat(heat): heat's own inputs on the open route`.

### Task 2: Earth Engine recipes for heat's own inputs and ranges (`heat_ee`)

**Files:**
- Modify: `src/ghsci/imagery/heat_ee.py`
- Test: `tests/unit/test_imagery_heat_ee.py` (MagicMock `ee`, as slice 2)

**Interfaces:**
- Consumes: slice 2's `Geometries`, `geometries`, `_collection`, `_means`, export helper inside `build`.
- Produces (legacy lines cited are the recipe; port them line by line):
  - `ASSETS = {"shdi": ".../GUHVI/SHDI", "imr": ".../GUHVI/IMR", "coastlines": ".../GUHVI/OpenStreetMap_GlobalCoastlines"}` (`projects/ee-global-indicators/assets/GUHVI/*`), `LCZ = "RUB/RUBCLIM/LCZ/global_lcz_map/latest"`, `WORLDPOP = "WorldPop/GP/100m/pop_age_sex_cons_unadj"`.
  - `asset_versions() -> dict[str, str]` — `updateTime` per `ASSETS` key, one `ee.data.getAsset` each.
  - `collection_ids(name: Literal["lcz", "worldpop"], g: Geometries) -> list[str]` — sorted `system:index` of the images over `g.search` (one `aggregate_array` info call).
  - `inputs(g: Geometries, ids: dict[str, list[str]], grids: dict[str, Grid], dest: Path) -> list[str]` — exports `lcz` (`LCZ_Filter` mosaic remapped to `lcz.RANK`, `legacy:1477-1483`, `1840-1870`), `popv` (`legacy:1503-1560`, sum of `M/F_0,1,65,70,75,80` over `population` × 100, `.updateMask(neq(0))`), `cdr` (`legacy:1564-1652`, its own mask `neq(0)`), `shdi`, `imr` (`legacy:1658-1669`), each from images filtered to the pinned `ids` (LCZ, WorldPop), mosaicked as legacy does, **unclipped**, value + `_mask` bands onto `{name}.tif` per grid exactly as `build` writes them; returns the bands.
  - `water(g: Geometries) -> dict[str, Any]` — GeoJSON FeatureCollection of the coastline polygons intersecting `g.region` (`legacy:976-987`), one `getInfo`.
  - `ranges(window: tuple[str, str], g: Geometries, ids: dict[str, list[str]], scale_m: float) -> dict[str, tuple[float, float] | None]` — raw `minMax` of `lst`, `lsa`, `ndvi`, `ndbi`, `lcz`, `popv` (each clipped to the region as legacy clips, reduced over `g.simplified` at `scale_m`, `legacy:1676-1923`), all in **one** `info` call; `None` for a band with no pixel. `lsa` is reduced after legacy's inversion and `ndvi` after its sign flip (`legacy:1729`, `1760`), so the returned pair is already in scoring space.

- [ ] **Step 1:** Tests: `test_inputs_export_unclipped_masks` (no `.clip` on the exported images; mask bands from `.mask()`), `test_popv_masks_zero` (`neq(0)` mask applied before export), `test_inputs_read_only_pinned_images` (collections filtered by `ids`), `test_ranges_are_one_info_call` (one `getInfo`/`info`, keys `{"lst","lsa","ndvi","ndbi","lcz","popv"}`), `test_asset_versions_are_update_times`, `test_collection_ids_sorted`, `test_water_is_one_call`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS; gates.
- [ ] **Step 5:** Commit `feat(heat): legacy's Earth Engine recipes for heat's own inputs and ranges`.

### Task 3: `heat_inputs.py`, Earth Engine route; composites name their collections

**Files:**
- Modify: `src/ghsci/imagery/heat_inputs.py`, `src/ghsci/loaders/builtins/_hot_season_legacy.py` (feature attributes gain `scene_ids_by_collection`; `reviewed` untouched)
- Test: `tests/unit/test_heat_inputs.py`, `tests/unit/test_hot_season_legacy_routes.py`

**Interfaces:**
- Consumes: Task 1's `Inputs`; Task 2's `inputs`, `water`, `ranges`; `legacy_heat.read_grids`-style reading of the exported files; `legacy_heat_inputs.land_share`.
- Produces:
  - `ee_inputs(g: Geometries, ids: dict[str, list[str]], points: dict[str, Points], region_m: Any, dest: Path, *, window: tuple[str, str], scale_m: float) -> Inputs` — `layers` from Task 2's export, `land` from `land_share` on the coastline polygons written to `dest / "water.geojson"`, `ranges` = `heat_ee.ranges(...)`; `details` `{"lcz": "earth_engine", "ages": "worldpop_gp_100m", "grdi": True, "land_share": "guhvi_coastlines"}`.
  - `scene_ids_by_collection` in the legacy composites' feature attributes: `{"landsat_lst": [...], "landsat_toa": [...]}` or `{"sentinel2": [...]}` (EE) / `{sensor: [...]}` (open), from the pin's `scene_ids`.

- [ ] **Step 1:** Tests: `test_ee_inputs_take_ranges_from_earth_engine` (stub `heat_ee`; `Inputs.ranges` equals the stub's), `test_ee_land_share_uses_the_coastlines` (a stub polygon halves a cell → 50.0); in the routes test file `test_layer_names_its_collections` (EE route attributes carry `{"landsat_lst": ["landsat_lst_1"], "landsat_toa": ["landsat_toa_1"]}`; `reviewed` attributes have no such key — `test_one_file_layers_are_unchanged` stays green).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS; gates.
- [ ] **Step 5:** Commit `feat(heat): heat's own inputs on Earth Engine, ranges in one call`.

### Task 4: The heat loader's legacy path

**Files:**
- Create: `src/ghsci/loaders/builtins/_urban_heat_legacy.py` (port of the replica's, reshaped below)
- Modify: `src/ghsci/loaders/builtins/urban_heat.py`, `src/ghsci/imagery/legacy_heat.py` (`unmeasured` wording and the buffer case), `src/ghsci/loaders/pins.py`, `docs/architecture/specs/loaders/urban_heat.md`
- Test: `tests/unit/test_urban_heat_legacy.py`, `tests/unit/test_loader_spec_parity.py` (unchanged list, spec parity must pass)

**Interfaces:**
- Consumes: slice 2's `window_of`, `scale_of`, `Layer.from_upstream`, `Layer.file`, `legacy_heat.grids/raster_grid/read_grids`; Tasks 1-3; `legacy_heat_index.index`, `Index`; `zonal.squares_to_cells`; `_heat_population.density_on`.
- Produces:
  - `UrbanHeatLoaderParams` gains `method: HeatMethod = "reviewed"` (import `HeatMethod` from `hot_season`), and injected `window: tuple[str, str] | None = None`, `legacy_scale_m: float | None = None`, `region_wkt: str | None = None`, `buffered_wkt: str | None = None`, `buffer_m: float | None = None` (from the region upstream's params). `@source_loader` gains `optional_upstream_loaders=[HEAT_SEASON]`.
  - Under a legacy method `resolve_runtime_params` refuses without `heat_season` (`ValueError` "urban_heat under legacy_open needs heat_season's window; heat_season did not run") or `metric_crs`, as `_hot_season_legacy.runtime` does.
  - `source_selector` under a legacy method: open → `{grdi, lcz, age_structure/<iso3>…, water}`; EE → `{heat_assets, lcz, age_structure}` where `lcz`/`age_structure` pin collection ids; every digest tagged `urban_heat_*_legacy_v1` and holding `method`, `legacy_scale_m`. Under `reviewed`: today's, byte for byte.
  - `LEGACY_RESULT_KEYS = {"hei": "legacy_exposure_index", "hsi": "legacy_sensitivity_index", "aci": "legacy_adaptive_capability_index", "guhvi": "legacy_guhvi", "guhvi_class": "legacy_guhvi_class"}` in `urban_heat.py`; `produces_observation_keys` = today's + these; `reviewed` retires them (`retired_observation_scopes`), a legacy run retires every `_CELL_KEYS` key it does not write, the own-pixel ones (`_heat_keys.OWN_PIXELS` suffix) included.
  - `_urban_heat_legacy.legacy_run(ctx: LoaderContext, p: UrbanHeatLoaderParams, upstreams: dict[str, Any], sources: dict[str, ResolvedSource]) -> LegacyRun` (`LegacyRun(metric_crs, grids: dict[str, Points], region_m, buffer_m, layers, land, index: Index)`): grids from params, the composite check (Global Constraints), satellite layers from `read_grids` (keys `lst`, `lsa` ← `albedo`, `ndvi`, `ndbi`), `popd` from `raster_grid`, the rest from `heat_inputs` per method, `index(layers, grids, region_m, buffer_m, land, ranges=inputs.ranges)`. Details: method, metric CRS, scale, window, ranges, quintiles, `inputs.details`, the composites' scene ids, `not_checked_against_legacy`.
  - `_urban_heat_legacy.derive(...) -> dict[str, tuple[str, np.ndarray]]` as the replica's (`squares_to_cells`, mean; mode for `lcz`, `guhvi_class`), on the grid `Grid.covering(metric_crs, buffer_m.bounds, scale)`.
  - `legacy_heat.unmeasured(region, area_km2, year, buffer_m) -> str | None` adds "a region buffer other than 1,600 m" and ends "…was not checked against legacy for {case}." (no "Use the reviewed method there"); it is a detail, never a refusal.
  - `URBAN_HEAT_DATASETS` gains `"heat_assets": "GUHVI assets on Earth Engine (SHDI, IMR, coastlines)"`, `"water": "OpenStreetMap water polygons"`.

- [ ] **Step 1:** First `test_reviewed_selectors_are_unchanged` (digests computed on the slice base with `year=2025`, `age_countries=["ESP"]`, pasted as literals) → passes before any change. Then: `test_legacy_without_season_is_refused`; `test_legacy_selectors_hold_method_and_scale` (switch either → every part's digest moves); `test_legacy_writes_inputs_and_results` (composites written by slice 2's `write_grids` on the real grids of a 6 km square, `heat_inputs` stubbed: observations for every `_CELL_KEYS` input key it had and the five `LEGACY_RESULT_KEYS`, majority for class); `test_layers_on_another_grid_are_refused`; `test_layers_of_another_season_are_refused` (layer `period` ≠ `heat_season` window); `test_without_deprivation_no_index_is_written` (no `shdi`/`imr` → no `aci`, `guhvi`, `guhvi_class` written, those keys retired, reason in details); `test_reviewed_retires_legacy_results`; `test_legacy_retires_reviewed_only_keys`; `test_pinned_inputs_read_nothing` (pins given → `asset_versions`, `collection_ids`, downloads not called); `test_outside_the_measured_range_runs_and_says_so` (6 km square: detail names "under 25 km²"; no "reviewed" in it).
- [ ] **Step 2:** Run → FAIL (except the digest test).
- [ ] **Step 3:** Implement; update `urban_heat.md` front matter and a "Legacy methods" section (as `s2_hot_season.md`).
- [ ] **Step 4:** Run → PASS; existing `test_urban_heat_*` unchanged and green; gates.
- [ ] **Step 5:** Commit `feat(heat): the heat loader runs legacy's index on both routes`.

### Task 5: Harness: the index, any place, the notebook and the index's live test

**Files:**
- Modify: `src/ghsci/testing/legacy_runs.py`
- Create: `testing/urban_heat_vulnerability_index.ipynb`, `testing/README.md` (ported, on the new API), `tests/integration/test_legacy_heat_index_live.py` (ported)
- Test: `tests/integration/test_legacy_runs.py`, `tests/integration/test_heat_layers_live.py` (index cases added)

**Interfaces:**
- Consumes: slice 2's `run_layers`, `LayerRun`, `layer_values`; Task 4's `legacy_run`; `legacy_reference.compare_heat(code, cells, index)`; `tests/_support/real_chain.write_population_raster` (offline test only).
- Produces:
  - `@dataclass(frozen=True) class Place: name: str; region: Any; metric_crs: str; year: int` and `place(city: str) -> Place` (reference city: region, MANIFEST srid, `int(hot_season[0][:4])`).
  - `run_heat(target: str | Place, method: Literal["legacy_open", "legacy_ee"], folder: Path, *, cache_dir: Path | None = None, population_path: Path | None = None) -> LayerRun` — `run_layers`'s project (same stable id rule, keyed by `Place.name`) plus `RasterGridLoader` (preset `POPULATION`, or `source_path=population_path`) and `UrbanHeatLoader` with `method`, `metric_crs`, `region_record_ref="project_region"`, `acquisition_region_record_ref="project_region_buffered"`; `run_layers` becomes `run_heat` without the last two loaders (same signature as today).
  - `legacy_cells(run: LayerRun, folder: Path) -> LegacyRun` — rebuilds the loader context and the urban_heat pins from the folder's catalog (`cache.sources.SourceCatalog.list_project_sources`) and calls Task 4's `legacy_run` (no new pin, no write).
  - `index_outcomes(run: LayerRun, folder: Path, city: str) -> dict[str, Any]` = `compare_heat(city, cells, index)`.
- Live: `test_heat_layers_live.py` gains `test_index_matches_legacy[city-method]` (1e-4 rule on legacy's cells for every input except `popd`, plus `hei` and `aci`, spec §6.9) and `test_index_under_the_protocol[city-method]` (records `compare_heat` outcomes; the owner's pass values gate it in slice 4, so it asserts nothing but that it ran). `test_percentile_against_earth_engine` (`GHSCI_EE_TESTS`): `weighted_quantile` vs Earth Engine's percentile on three fixed arrays, difference recorded (spec §6.9 tier list).

- [ ] **Step 1:** Offline tests in `test_legacy_runs.py`: `test_run_heat_runs_the_whole_chain` (stubs as today's tests + `population_path` raster; roles end with `raster_grid`, `urban_heat`; `legacy_cells(run, folder).index.cells["guhvi"]` has a value where every input is stubbed), and the existing two tests unchanged.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement; port the live index test and notebook to `run_heat`/`place`/`legacy_cells` (the notebook's own-region cell builds a `Place`).
- [ ] **Step 4:** Offline → PASS; live files collect; gates.
- [ ] **Step 5:** Commit `feat(heat): harness runs legacy's index through the runner`.

### Task 6: Save profile, smoke and slice review

- [ ] **Step 1: Save profile** (spec §6.8): `run_heat(Place("turin", <the slice-1 region: geocoder "Torino, Italy">, "EPSG:32632", 2025), "legacy_open", …)` twice, with `cProfile` around `urban_heat`'s save (`project_backend.apply_curated_write_batch`, called at `runner.py:536`); seconds per step and the top ten functions of the save into the ledger. A save change is slice 6's (its own PR); here only the measurement and a recommendation.
- [ ] **Step 2: Smoke:** `GHSCI_NET_TESTS=1 pytest tests/integration/test_heat_layers_live.py -k "lp and legacy_open"`: per input and sub-index, cells off by more than 1e-4, into the ledger; failures are slice-4 findings unless the chain does not run.
- [ ] **Step 3:** Adversarial review of `git diff <slice-3 base>..HEAD` (fresh reviewer, most capable model) with this plan's Review Focus; fix every critical and important finding test-first; repeat until no critical. Minors to the ledger.
- [ ] **Step 4:** Report to the owner: goal → built / not built → recommendation; numbers after. Ask before any Earth Engine run.
