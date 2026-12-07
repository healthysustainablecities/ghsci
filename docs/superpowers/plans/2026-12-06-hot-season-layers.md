# Hot-season layers (stage 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The two hot-season composites that `UrbanHeatLoader` builds become two layer loaders, `s2_hot_season` and `landsat_hot_season`; `UrbanHeatLoader` only extracts from them; no heat value moves.

**Architecture:** Both layer loaders are one module, `loaders/builtins/hot_season.py`: a shared base that owns the season (through `imagery/chelsa.py`), the scene source, the build through `imagery/layers.py` and the sentinel; each loader class states only its sensor's search, grid and reader. `UrbanHeatLoader` names both as required upstreams, reads the period from the two sentinels and fails if they differ. CHELSA's twelve means are kept in the shared download store.

**Tech Stack:** Python 3.12, Pydantic v2 strict, rasterio, the existing `ghsci.imagery` readers, `ghsci.loaders._artifact_cache`; SvelteKit tables for step names.

**Spec:** `docs/superpowers/specs/2026-12-03-sources-and-indices-design.md` (sections 1, 2, 3, 4, Costs, Gates). Stage 1 is on this branch's base (`feat/ndvi-year-layer`); its `imagery/layers.py`, `NdviYearLoader` and tests are the pattern.

## Global Constraints

- No heat value, lineage, retired scope or pinned detail changes: `tests/unit/test_imagery_value_pins.py::test_values_are_the_pinned_ones[heat]` passes with `tests/fixtures/imagery/value_pins.json` untouched.
- Key material unchanged: `canonical_digest({"recipe": RECIPE_VERSION, "sensor": <"landsat"|"sentinel2">, "grid": grid.__dict__, "scenes": scene_ids})`, `RECIPE_VERSION = "3"`; file names stay `landsat.tif`, `sentinel2.tif` (the pins name them and their folders).
- `RECIPE_VERSION` is one constant, defined in `hot_season.py`, imported by `urban_heat.py` (its climate-zone clip is keyed on it).
- Every sentinel attribute is in the form JSON gives back; a non-finite CHELSA mean stops the layer loader with a plain message.
- Roles, feature types, source slots and durable namespaces: `s2_hot_season`, `landsat_hot_season`. Both `required=False`, `upstream_loaders=["region"]`.
- `UrbanHeatLoader` no longer imports `landsat`, `sentinel2` search/readers, `build_composite`, `block_store` or `chelsa`.
- Python through `/Users/rschifan/Desktop/projects/ghsci/.venv/bin/python`, `PYTHONPATH=src:.`. Stage explicit paths only.
- Credits unchanged: `urban_heat` stays the credited row; the two layer rows are uncredited.

## Review Focus

1. A run that finds both files writes the same two sentinels as the run that built them (so heat is reused): compare attributes after a JSON round trip.
2. A season window that moves with the same scenes builds nothing and stores the new period on the sentinel.
3. One layer with no scene: heat writes what it still can and retires the rest, exactly as today's `*_tif is None` branches.
4. The two sentinels carrying different periods: heat fails, writes nothing.
5. CHELSA read once per region across the two loaders and across runs when the store is bound; twice per run when the cache is off; `fixed` season reads none.

---

### Task 1: CHELSA kept in the shared store; the season as one function

**Files:**
- Modify: `src/ghsci/imagery/chelsa.py`
- Test: `tests/unit/test_imagery_chelsa.py` (create if absent; else extend the existing CHELSA tests' file)

**Interfaces — Produces:**
- `chelsa.VERSION: str = "V.2.1/1981-2010/tasmax"`
- `chelsa.kept_monthly_tasmax(region, *, cache_dir: Path | None, catalog_path: Path | None, cache_enabled: bool) -> list[float]`: `monthly_tasmax(region)` kept as `tasmax.json` under `cache_dir / canonical_digest({"chelsa": VERSION, "region": region.wkb_hex})[:16]` through `ac.get_or_build_cached_at` (never forced); with `cache_dir is None` reads directly. Raises `ValueError("CHELSA has no temperature over the region for month N")` when a mean is not finite (checked on both paths, before anything is kept).
- `chelsa.hot_season(season: str, start_month: int, monthly: list[float] | None, year: int, today: date) -> tuple[str, str, int]`: ISO first day, ISO day after, start month used (`hottest_start_month(monthly)` when `monthly` is given, else `start_month`).

- [ ] Step 1: tests — `test_kept_means_are_read_once` (count calls to `monthly_tasmax` via monkeypatch over two calls with a catalog bound under `tmp_path`: 1), `test_cache_off_reads_every_time` (2), `test_no_store_reads_directly`, `test_a_missing_month_stops` (`monthly_tasmax` returns a NaN → `ValueError`, and nothing is kept: second call reads again), `test_hot_season_fixed_and_chelsa` (fixed 6/2025 with today 2026-01-01 → `("2025-06-01","2025-10-01",6)`; chelsa with hottest from month 12 → start month 12 and the window `season_window` gives).
- [ ] Step 2: run, expect failures (names not defined).
- [ ] Step 3: implement.
- [ ] Step 4: run, expect pass. Commit `feat(imagery): CHELSA's monthly means are kept, the hot season is one function`.

### Task 2: `layers.py` writes the whole batch

**Files:**
- Modify: `src/ghsci/imagery/layers.py`, `src/ghsci/loaders/builtins/ndvi_year.py`
- Test: `tests/unit/test_imagery_layers.py`

**Interfaces — Produces:**
- `layers.layer_batch(ctx, *, feature_type_id, type_slug, geometry, cached: CacheBuildResult | None, tif: str, run: dict, details: dict) -> CuratedWriteBatch`: one sentinel (`layer_sentinel`), `details_json=details`, `required_artifacts=[layer_artifact(cached, tif)]` when there is a file, else none. `NdviYearLoader`'s inner `batch` closure is replaced by it (three loaders, one implementation).

- [ ] Step 1: test `test_layer_batch_with_and_without_a_file` (one feature; artifact members `[tif, "meta.json"]` with a file, `[]` without; details passed through).
- [ ] Step 2: fail; Step 3: implement, switch `ndvi_year.py`; Step 4: `tests/unit/test_imagery_layers.py tests/unit/test_ndvi_year_loader.py tests/unit/test_imagery_value_pins.py` pass. Commit `refactor(imagery): a layer loader's batch is built in layers.py`.

### Task 3: The two hot-season layer loaders

**Files:**
- Create: `src/ghsci/loaders/builtins/hot_season.py`
- Create: `docs/architecture/specs/loaders/s2_hot_season.md`, `docs/architecture/specs/loaders/landsat_hot_season.md` (from `SPEC_TEMPLATE.md`, as `ndvi_year.md`)
- Modify: `tests/unit/test_loader_spec_parity.py` (roster), `tests/_support/sentinel2.py`
- Test: `tests/unit/test_hot_season_layers.py`

**Interfaces — Consumes:** Task 1's `chelsa.kept_monthly_tasmax`, `chelsa.hot_season`; Task 2's `layers.layer_batch`; `layers.build_layer`.

**Interfaces — Produces:**
- `hot_season.RECIPE_VERSION = "3"`.
- `HotSeasonParams` (extra=forbid, frozen): `feature_type_id: FeatureTypeId`, `year`, `season: Literal["chelsa_tasmax","fixed"] = "chelsa_tasmax"`, `season_start_month = 6`, `region_record_ref = "project_region"`, `acquisition_region_record_ref = "project_region"`, injected `acquisition_bounds`, `monthly_tasmax: list[float] | None`, and `fetch_cache_dir: str | None`, `fetch_cache_catalog_path: str | None`, `fetch_cache_enabled: bool = True`. `S2HotSeasonParams(HotSeasonParams)` adds `stac_url`, `collection`, `max_scene_cloud_pct` (today's `sentinel2_stac_url`, `sentinel2_collection`, `max_scene_cloud_pct` defaults).
- `LandsatHotSeasonLoader` (role/type/namespace `landsat_hot_season`, `TIF="landsat.tif"`, `BANDS=["lst_c","albedo","lst_c_count","albedo_count"]`, sensor `"landsat"`), `S2HotSeasonLoader` (`s2_hot_season`, `"sentinel2.tif"`, `["ndvi","ndbi","ndvi_count","ndbi_count"]`, sensor `"sentinel2"`). Each: `resolve_runtime_params` (bounds; means under `chelsa_tasmax`), `resolve_source_with_context` (window as of today UTC + own search; identity `tagged_digest("hot_season_scenes", [start, end], scene_ids)`; metadata `hot_season`, `start_month`, `items`), `derive`.
- Sentinel `run` facts: `period: [start, end]`, `season: {"rule": p.season, "monthly_tasmax": [...] | None, "start_month": n}`, `scenes_found`. Build facts in `meta.json`: `scenes_with_clear_pixels`. No scene: `reason="no_scenes"`, `bands`, `scene_ids=[]`, `scenes_with_clear_pixels=0`.
- Details: `recipe_version`, `season`, `hot_season`, `scenes_found`, `composite_cache` (when built or found), `outcome`.
- Readers exactly as today: Landsat `landsat.covering_grid(items, bounds)`, `landsat.scene_reader(grid, blocks=blocks)`, `layers=2`, default reads; Sentinel-2 `sentinel2.covering_grid(items, bounds, 40.0)`, `sentinel2.index_pass_on_tiles(grid, [("nir","red"),("swir16","nir")], SCL_EXCLUDED | {6}, blocks=blocks)` over `sentinel2.passes(items)`, `reads=sentinel2.MAX_READS`. The 40 m and the water class constants move here from `urban_heat.py`.
- Test support: `s2.HOT_TYPE_IDS`, `s2.hot_season_context(tmp_path, role, **params)`, `s2.run_hot_season(tmp_path, upstreams, **params) -> dict[str, CuratedWriteBatch]` (both layers; each gets its own parameters out of `params`), `s2.layer_upstream(batch, slug)` (generalised from stage 1's, which hard-codes `ndvi_year`).

- [ ] Step 1: tests in `test_hot_season_layers.py`, on `s2.heat_setup`'s scenes: each loader writes one sentinel with its bands, period, season and a file with 4 bands; `test_found_file_writes_the_same_sentinel` (second derive: outcome hit, attributes equal after `json.loads(json.dumps())`); `test_moved_window_same_scenes_builds_nothing` (second derive with a `resolved_source` whose `hot_season` differs and items equal: no build, sentinel period is the new one, path equal); `test_no_scene_sentinel` (each loader); `test_source_identity_moves_with_a_scene_and_with_the_window`; `test_chelsa_season_reaches_the_sentinel` (`chelsa_tasmax` with `s2.chelsa_months`: `season.start_month`, twelve means as floats); `test_fixed_season_reads_no_climate` (CHELSA replaced by a function that fails); `test_a_missing_month_stops_the_loader`; `test_hook_needs_runtime_params`; `test_layer_files_equal_todays_composites` is covered by the pins in Task 4, not here.
- [ ] Step 2: fail. Step 3: implement the module and the two specs; add both roles to the parity roster. Step 4: `tests/unit/test_hot_season_layers.py tests/unit/test_loader_spec_parity.py` pass; `ruff`, `mypy --strict src/ghsci`. Commit `feat(loaders): the hot-season composites are layer loaders`.

### Task 4: `UrbanHeatLoader` extracts; the layers are in every plan

One commit: the loader, the resolver and their tests cannot pass apart.

**Files:**
- Modify: `src/ghsci/loaders/builtins/urban_heat.py`, `docs/architecture/specs/loaders/urban_heat.md`
- Modify: `src/ghsci/orchestration/resolver/apply_resolution.py` (params of the three loaders; keyword `climate_cache_dir` on `resolve_apply_args`, `_shape_apply_args`, `_shape_osm_chain`, `_settings_only_args`; `_SETTINGS_ONLY_IDS`), `apply_provisioning.py` (two feature types, two uncredited source rows: "Sentinel-2 L2A", "Landsat Collection 2 Level-2")
- Modify the callers that pass the cache folders: `src/ghsci/launch/run_launcher.py` (`RunPaths.climate_cache_dir`, both constructors: `data/cache/climate`, `deployment.cache.dir_for("climate")`), `src/ghsci/orchestration/worker.py`, `src/ghsci/workflow/phase_thunks.py`
- Modify tests: `tests/_support/sentinel2.py` (`run_heat` runs the two layers then heat; `pinned(..., artifacts_from=[...])` takes several batches), `tests/unit/test_imagery_value_pins.py`, `tests/unit/test_urban_heat_loader.py`, `tests/contract/test_urban_heat_loader_contract.py`, `tests/integration/test_urban_heat_reapply.py`, `tests/integration/test_urban_heat_live.py`, `tests/integration/test_urban_heat_40m_live.py`, `tests/perf/heat_probe.py`, `tests/unit/assets/test_asset_graph.py`, `tests/unit/assets/test_impact.py`, `tests/integration/test_resolver_uses_raster_grid_chain.py`, `tests/integration/test_custom_areas_add_up.py`, `tests/unit/test_attribution.py`, `tests/unit/test_gtfs_coverage_basis.py`, plus any roster the full run names.

**Interfaces — Consumes:** Task 3's loaders and sentinel attributes; `layers.Layer`.

**Interfaces — Produces:**
- `UrbanHeatLoaderParams`: `year`, `scale_m`, `metric_crs`, `region_record_ref`, `acquisition_region_record_ref` only. `upstream_loaders=["region","raster_grid","landsat_hot_season","s2_hot_season"]`.
- `resolve_source_with_context`: GRDI only — identity `tagged_digest("grdi", grdi_missing)`, metadata `{"grdi_missing": [...]}`. No `resolve_runtime_params`.
- `derive`: `landsat = Layer.from_upstream(upstreams["landsat_hot_season"], ...)`, same for Sentinel-2; `if landsat.meta["period"] != s2.meta["period"]: raise ValueError("UrbanHeatLoader: the two hot-season layers were built for different seasons (...); run again")`; `start, end = period`; details keep `recipe_version`, `season` (the rule), `hot_season`, `monthly_tasmax`, `metric_crs`, `scale_m`, `sentinel2_resolution_m`, `landsat_scene_ids`, `sentinel2_scene_ids`, `sentinel2_scenes_with_clear_pixels`, `landsat_scenes_with_clear_pixels`, `lcz_*`, `worldpop`, `grdi`, `keys_written`, all from the sentinels where they were the composites'. `{name}_composite_cache` is dropped (the layers' details hold it). Required artifacts: the climate-zone clip only.
- Resolver: `params_by_role["urban_heat"] = {year, scale_m, region_record_ref, acquisition_region_record_ref}`; each layer gets `feature_type_id, year, season, season_start_month, region_record_ref, acquisition_region_record_ref` and, when `climate_cache_dir` is given, the three `fetch_cache_*`; with none given the loader reads CHELSA directly.

- [ ] Step 1: tests. Pins switch to the new `run_heat`. In `test_urban_heat_loader.py`: tests of composite building, of the season hook and of the scene source move to `test_hot_season_layers.py` or are dropped where Task 3 covers them; add `test_heat_builds_nothing_itself` (search, readers, `build_composite`, `chelsa.monthly_tasmax` replaced by functions that fail; heat runs on prepared layers), `test_layers_of_different_seasons_stop_heat` (no batch), `test_one_layer_without_a_file` (each sensor: today's keys written and retired), `test_heat_source_is_grdi_only`. In `test_urban_heat_reapply.py`: harness gains the two loaders, durable `artifact_dir`, catalog; identical rerun writes nothing and builds nothing; outage (search raises) → layers failed, heat skipped, run `partial_success`, earlier observations current; removed layer file → rebuilt, heat reruns, values not rewritten. Resolver tests: chain order, params per role, `climate_cache_dir` reaches both layers and not heat; method/season change in `test_impact.py` → layers `will_update`, heat `will_check`.
- [ ] Step 2: run them, expect failures. Step 3: implement. Step 4: decorator+unit+contract tiers, then `tests/integration tests/e2e`; `ruff`, `mypy --strict`. Commit `refactor(urban-heat): UrbanHeatLoader extracts from the two hot-season layers`.

### Task 5: Frontend names and group

**Files:** `svelte/src/lib/workflow/vocabulary.ts` (`STEPS`, `LAYER_ROLES`, `LOADER_ORDER`, `LOADER_NOUNS`), `svelte/messages/{en,es,es.review}.json` (`layer_s2_hot_season`, `layer_landsat_hot_season`), their tests.

- `STEPS.s2_hot_season = 'Vegetation and built-up, hot season (Sentinel-2)'`, `STEPS.landsat_hot_season = 'Surface temperature, hot season (Landsat)'`; order: after `ndvi_year`, Sentinel-2 then Landsat, before the measuring steps.
- [ ] Tests first (vocabulary and workflow-model tests list the roles), then the tables; `npm run check`, `npm run lint`, `npx vitest run`. Commit `feat(analysis): the hot-season layers in the run's steps`.

### Task 6: Documents

`docs/architecture/05_DATA_PIPELINE.md` (loader list), `METHODOLOGY_DECISIONS.md` and ADR 0019 where they say `UrbanHeatLoader` composites, `CHANGELOG.md`, `docs/architecture/CACHING.md` (CHELSA in the download store). Commit `docs: the hot-season layers`.

### Task 7: Gate on a real city (scratch, not committed)

A copy of one city prepared with main's code: run heat with main's code, then this branch, then again. Compare scene ids first; then the two rasters pixel for pixel with the old `urban_heat` composites; then every heat observation (values differing, rows rewritten); the second branch run builds nothing and rewrites nothing.
