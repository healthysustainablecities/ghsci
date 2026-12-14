# Urban heat: reuse and modularity refactor — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Revised 2026-12-11** after an adversarial review of the first draft (six important corrections: hot-season params forbid `buffer_m`; grid-less `Points` in `on_lattice` tests; `grid_raster` re-validating; cache-off still writing; unlisted callers; indicator code hashes move). **Revised again** after a second review (eight important: `age_figures` fate; `test_imagery_modis` caller; retry only a damaged read-back; Task 7 notebook/README/internal import; import-linter instead of `ast` tests; dict population primitive; the lattice centres' ≤3e-14° shift; `on_lattice` keeps its arithmetic).

**Goal:** Fix the eight important findings of the 2026-12-11 reuse/modularity review of `feat/heat-legacy-open-port`, so every concern has one home and no module reaches into another's privates, without changing any computed figure (except finding 6, a bug).

**Architecture:** Grids are `imagery.grid.Grid` everywhere; `Points` is "centres of a grid (with it) or arbitrary points". One home per concern: legacy's study setup (`_legacy_study`), WorldPop age files and pins (`_age_structure`), the project grid's cells and raster (`_upstreams`), the grid-pair file format (`legacy_grid`), Earth Engine pixel export (`earth_engine_client`), legacy's population inputs (`imagery.legacy_heat_inputs`), "monthly means kept per region" (`_artifact_cache.kept_values`, shared by CHELSA and MODIS). Test-only parity code moves to `ghsci.testing`.

**Tech Stack:** Python 3.12, numpy, rasterio (`MemoryFile`), import-linter, shapely, pydantic, the repo's artifact cache.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§1 "Modular and reused").

## Global Constraints

- Behaviour preserved: computed values unchanged; `tests/unit/test_imagery_value_pins.py`, `test_hot_season_layers.py`, `test_urban_heat_loader.py` pins unchanged. What moves, on purpose: Task 4 (density reads the configured band; band 1 unchanged), Task 5 (every heat indicator's code hash, since `_heat_keys` changes — breaking projects is OK), Task 6 (the MODIS cache's key and location; old `modis_season/*.json` orphaned), Task 1 (lattice centres shift ≤3e-14°, far under the 1e-4 tolerance; reviewer patched the new arithmetic in and 184 pinned unit tests passed).
- No compatibility shims or re-export aliases: a moved name is moved and every caller (src, tests, scripts, docs) updated. Delete the existing aliases this plan touches: `heat_season.__all__`'s `scale_of`/`window_of`/`HEAT_SEASON` (Task 2), `urban_heat._DATASETS` (Task 5).
- The nine imagery modules this branch adds (`ee_emulation, heat_ee, heat_inputs, legacy_grid, legacy_heat, legacy_heat_index, legacy_heat_inputs, modis, usgs`) import nothing from `ghsci.loaders` and nothing from `ghsci.imagery.layers` (loader glue on main, with `chelsa`): an import-linter `forbidden` contract in `pyproject.toml` (`[tool.importlinter]`, already run by `make lint`), `allow_indirect_imports = true` (modis→chelsa→`loaders._artifact_cache` is lazy and allowed). Task 4.
- No `# noqa: SLF001` in `urban_heat.py` / `_urban_heat_legacy.py` after Task 5 (ruff's `SLF` is not selected, so the noqa comments are inert: the move removes the private access; no extra test).
- Gates per task: `PATH="$PWD/.venv/bin:$PATH" make lint type-check`; `make test-fast` (≈3 min, background); `test_imports_and_threads` preload list updated when a lazy import moves.
- Stage specific files; never `git add -A`; never stage `docs/architecture/METHODOLOGY_DECISIONS.md` nor the uncommitted `tests/unit/test_legacy_heat_method.py` (slice 4's hsi work, edited in Task 7 but not staged). One PR after all slices, on the owner's word.

## Review Focus

1. `Points` of arbitrary coordinates (29 test sites, reprojected lattices) keep working; `points.grid` is `None` for them, and the six callers needing a grid (`heat_inputs:102`, `_hot_season_legacy:234`, `_urban_heat_legacy:260,474`, `write_grids`, `on_lattice`) get a clear `ValueError` via `grid_of`. → Task 1 `test_points_without_a_grid_have_none`.
2. Grid equivalence: `Grid.covering` must equal, field for field (exact, not atol), the `Grid` the deleted `raster_grid(_centres(...))` gave — seven reference cities, bounds on a multiple, negative coordinates, the degree step `DEGREE_KM`. `Grid.__dict__` feeds the hot-season cache key and the stored-layer grid check. Second review computed it: exact for all seven cities at 1 km and 100 m, cells and lattice. → Task 1 Step 1 one-off proof (scratchpad script, ledgered; not a permanent test — it is a migration check, not behaviour).
3. A multi-band population raster with `band: 2`: density reads band 2. → Task 4 `test_density_reads_the_grids_band`.
4. Kept monthly means: cache off or no `cache_dir` → read every time and nothing written; a damaged kept file → read once more; a failing *read* (e.g. MODIS month empty) → raised once, not retried; a cached hit → not read. Same for CHELSA and MODIS. → Task 6.
5. Earth Engine export: only value bands map `-9999` to NaN; mask and count bands never. → Task 3 `test_only_value_bands_lose_no_data`.

---

### Task 1: Legacy grids are `Grid`s (finding 2)

**Files:** Modify `src/ghsci/imagery/grid.py`, `ee_emulation.py` (`Points`), `legacy_grid.py` (delete `_centres`, `raster_grid`), `legacy_heat_inputs.py` (`on_lattice`), `modis.py:89-91`, `heat_inputs.py:102`, `src/ghsci/loaders/builtins/_hot_season_legacy.py:234`, `_urban_heat_legacy.py:260,474`. Tests: `tests/unit/test_imagery_grid.py` (or the `Grid` test file), `test_imagery_legacy_grid.py`, and the fixtures that build grids or call `raster_grid`: `test_imagery_legacy_heat_inputs.py:165,261` (`TWO_CELLS` and the second fixture → `Points.on(Grid(...))`), `test_imagery_legacy_heat.py:108-111` (`test_raster_grid_centres_are_the_points` deleted with `raster_grid`), `test_imagery_heat_ee.py:104`, `test_urban_heat_legacy.py:108`.

**Interfaces — Produces:**
- `Grid.centres(self) -> tuple[NDArray[float64], NDArray[float64]]`: pixel-centre meshgrid of shape `self.shape`, rows from the north, by the arithmetic `modis.py:89-91` uses today (not `rasterio.transform.xy`, which returns flat arrays).
- `Points.on(grid: Grid) -> Points` (classmethod) and field `Points.grid: Grid | None = None` (last field). Callers needing a grid read `points.grid` and raise `ValueError("legacy's grids are a Grid's centres; these points are not")` when `None` (one small helper in `legacy_grid`: `grid_of(points) -> Grid`; no `raster()` method).
- `legacy_grid.grids(...) -> dict[str, Points]` unchanged signature, built as `Points.on(Grid.covering(crs, buffer.bounds, scale_m))` and `Points.on(Grid.covering("EPSG:4326", around, step))`.

- [ ] Step 1: before touching code, a scratchpad script records old `raster_grid(_centres(...))` per reference city (seven, 1 km and 100 m) plus three synthetic cases (bounds on a multiple; negative bounds; lattice step `DEGREE_KM`); after Step 3 it asserts `Grid ==` (exact) against `grids(...)[name].grid` and centres within 3e-14. Result ledgered. Failing tests: `test_grid_centres_are_its_pixels_middles` (3×2 grid, exact values); `test_points_without_a_grid_have_none`.
- [ ] Step 2: RED (`AttributeError: centres`/`on`).
- [ ] Step 3: implement; replace every `raster_grid(p)` with `grid_of(p)`; `on_lattice` keeps today's arithmetic, read from the grid: `cols = floor((x - g.west)/g.res)`, `rows = floor((g.north - y)/g.res)` (not `rasterio.transform.rowcol`: in rasterio 1.5.2 it flattens 2-D input, returns int32, inverts by `linalg.solve`); `modis` uses `grid.centres()`; update the listed test fixtures.
- [ ] Step 4: GREEN; gates; value pins unchanged; run the Step 1 script. A synthetic `Grid` differing by float rounding (first review: 18 in 40,000 random lattice regions at ~1e-15) → take `Grid.covering`'s value, ledger a Ruling (such regions re-key once).
- [ ] Step 5: commit `refactor(heat): legacy's grids are Grids; one way to their centres`.

### Task 2: One legacy study setup (finding 3)

**Files:** Create `src/ghsci/loaders/builtins/_legacy_study.py` (its own module: `_layer_roles` must stay import-free for the indicators' code-hash fence). Modify `heat_season.py:109-134` (drop `scale_of`/`window_of`/`HEAT_SEASON` from its `__all__`; edit `test_heat_season_loader.py:171-177`, which calls `heat_season.window_of`, to import from `_layer_roles`), `_hot_season_legacy.py:44-77,99-101,225-234`, `_urban_heat_legacy.py:57-88,371-374,395-400`. Test: `tests/unit/test_legacy_study.py`.

**Interfaces — Produces** (`_legacy_study`):
- `study_params(upstreams, *, region_ref: str, buffered_ref: str, owner: str) -> dict[str, str]` → `{"region_wkt", "buffered_wkt"}` via `_upstreams.region_polygon` (both). No `buffer_m`: hot-season params forbid extras; `_urban_heat_legacy.runtime` reads `buffer_m` from the buffered feature itself (its only consumer).
- `season_params(upstreams, *, method: str, metric_crs: str | None, owner: str) -> dict[str, Any]` → `{"window", "legacy_scale_m"}`; raises today's two `ValueError` messages verbatim.
- `regions(p) -> tuple[Any, Any]` (EPSG:4326 from `p.region_wkt`, `p.buffered_wkt`).
- `in_metric(p) -> tuple[Any, Any]` (both regions in `p.metric_crs`); callers pass them to `legacy_grid.grids(region_m, buffer_m, p.metric_crs, p.legacy_scale_m)` directly (no wrapper), so `legacy_run` reprojects once.
- Both `_regions` deleted. `regions` keeps urban's `None` check (raises `ValueError` naming the missing WKT); hot-season gains it.

- [ ] Step 1: failing tests — `test_study_params_are_the_region_and_its_buffer`, `test_season_params_refuse_without_season`, `test_season_params_refuse_without_metric_crs` (exact messages), `test_regions_refuse_without_wkt`, `test_in_metric_reprojects_both`.
- [ ] Step 2: RED. Step 3: implement; switch the three loaders. Step 4: GREEN; existing loader tests unchanged; gates.
- [ ] Step 5: commit `refactor(heat): one legacy study setup for the three loaders`.

### Task 3: One Earth Engine export, one grid-pair file format (finding 8)

**Files:** Modify `src/ghsci/imagery/earth_engine_client.py`, `heat_ee.py:265-291`, `green_ee.py:45,140-161`, `legacy_grid.py` (`write_grids`, `read_files`), `_hot_season_legacy.py:252`. Tests: `tests/unit/test_earth_engine_client.py`; heat and green EE unit tests whose fakes patch `earth_engine_client.geotiff` move to faking `ee.data.computePixels` bytes (or to patching `pixels`) — list them by `grep -rln "geotiff" tests/unit` in Step 1.

**Interfaces — Produces:**
- `earth_engine_client.NO_DATA = -9999.0` (sole definition; `heat_ee._NO_DATA`, `green_ee._NO_DATA` deleted).
- `earth_engine_client.pixels(image, grid: Grid, *, values: Sequence[int]) -> NDArray[float64]`: `computePixels` for `grid`, read from the returned bytes with `rasterio.MemoryFile` (no temporary file), all bands float64, `NO_DATA → NaN` only on 0-based band indices `values`. `geotiff()` is deleted if `pixels` becomes its only caller (check `grep -rn "geotiff(" src`).
- `legacy_grid.band_names(keys: Iterable[str]) -> list[str]` → `[k, f"{k}_mask", …]`; `legacy_grid.write_grid(path: Path, grid: Grid, stack: NDArray[float64]) -> None` (float64, `grid.profile`). `write_grids`, `heat_ee._export` use both; `read_files` parses with `band_names`; `_hot_season_legacy` uses `band_names(heat_ee.BANDS[...])`.
- Green keeps its region mask (`inside`) and float32 two-band write, on `pixels(..., values=[0])`.

- [ ] Step 1: failing tests — `test_only_value_bands_lose_no_data` (fake 4-band GeoTIFF bytes: bands 0,2 hold a -9999 pixel, bands 1,3 hold 0 and -9999-free masks → only 0,2 get NaN); `test_band_names_pair_each_key_with_its_mask`; extend the existing `test_grids_round_trip` (`test_imagery_legacy_heat.py:720`) rather than a new round-trip test. Existing fakes to move: `test_imagery_heat_ee.py:143,206`, `test_imagery_green_ee.py:80,93,160` (patch `earth_engine_client.geotiff`), `test_earth_engine_client.py:185-213` (direct `geotiff` calls).
- [ ] Step 2: RED. Step 3: implement; update the EE test fakes. Step 4: GREEN; green and heat EE tests keep their expected values; gates.
- [ ] Step 5: commit `refactor(imagery): one Earth Engine pixel export and one grid-pair file format`.

### Task 4: Legacy's population inputs live in imagery; the grid's band is read (findings 4, 6)

**Files:** Modify `src/ghsci/imagery/legacy_heat_inputs.py` (add `ages`, `density`; docstring line 9), `heat_inputs.py:61-67`, `legacy_grid.py` (delete `read_grids` and the `Layer as LayerFile` import), `src/ghsci/loaders/builtins/_upstreams.py` (add `grid_raster`), `_urban_heat_legacy.py:9,359-368,405,412`. Delete `src/ghsci/loaders/builtins/_heat_population.py` (including `age_figures`, which has no src caller; `urban_heat.py:468-469`'s inline `rates(band_means(...))` stays the one version) and `tests/unit/test_heat_population.py` (its `legacy_ages`/`legacy_density` tests move; the `age_figures` test at `:59-68` is deleted). Update callers: `tests/unit/test_heat_inputs.py:15,47` (monkeypatch target → `legacy_heat_inputs.ages`), `tests/integration/test_legacy_heat_inputs_live.py:219-259`, `test_imagery_legacy_heat.py:738` and `test_hot_season_legacy_routes.py:262` (`read_grids(layer)` → `layer.grids()`), `tests/unit/test_urban_heat_legacy.py:164` fixture (valid grid params). Also `src/ghsci/imagery/layers.py` (`Layer.grids`), `pyproject.toml` (`[tool.importlinter]` contract). Tests: `test_imagery_legacy_heat_inputs.py`, `test_upstreams_helpers.py`.

**Interfaces — Produces:**
- `legacy_heat_inputs.ages(bands, profile, grids) -> tuple[dict[str, Layer], dict[str, Layer]]` — today's `legacy_ages`, unchanged body.
- `legacy_heat_inputs.density(path: Path | str, grids, *, band: int = 1) -> dict[str, Layer]` — today's `legacy_density` reading `band` through `file_at(..., band=band)`.
- `_upstreams.grid_raster(grid_result: LoaderRunResult, *, owner: str) -> RasterGridLoaderParams`: `RasterGridLoaderParams.model_validate(grid_result.params)` (imported inside the function: a top-level import cycles via `_raster_grid_canonical`); `ValueError` naming `owner` and "population raster" when `source_path` is `None`. No file re-validation: the grid loader validated band and file in this apply (`raster_grid.py:1231`). `custom_areas._cell_shares` uses it for its `model_validate` line and keeps its own open-and-`validate_raster_source` (it needs the profile).
- `imagery.layers.Layer.grids(self, names: tuple[str, ...] = ("cells", "lattice")) -> dict[str, dict[str, ee_emulation.Layer]]` = `legacy_grid.read_files(list(self.meta["bands"]), {n: self.file(n) for n in names})`: replaces `read_grids` for the loader and both tests (layers may import legacy_grid; not the reverse).
- Import-linter contract `heat imagery does not import loaders`: `type = forbidden`, `source_modules` = the nine, `forbidden_modules = ["ghsci.loaders", "ghsci.imagery.layers"]`, `allow_indirect_imports = true`.

- [ ] Step 1: move the `legacy_ages`/`legacy_density` tests to `test_imagery_legacy_heat_inputs.py` against the new names (RED: import error); add `test_density_reads_the_grids_band` (2-band 100 m UTM raster, band 1 = 1, band 2 = 7 per pixel, `band=2` → 700/km²); `test_grid_raster_without_a_path_says_so`; add the import-linter contract first and watch `make lint` fail on `heat_inputs:61` and `legacy_grid:23` (RED).
- [ ] Step 2: RED. Step 3: implement; the loader passes `grid_raster(...).band`; delete `_heat_population.py`. Step 4: GREEN; popd test unchanged at band 1; gates.
- [ ] Step 5: commit `refactor(heat): legacy's population inputs in imagery; density reads the grid's band`.

### Task 5: The heat loaders share no privates (finding 1)

**Files:** Modify `_heat_keys.py`, `_age_structure.py`, `_upstreams.py`, `urban_heat.py`, `_urban_heat_legacy.py`, `custom_areas.py:141-150`, `greenness.py:161-165`, `sample_point.py:949-954,963-967,971-990` (the `grid_cell` filter and the population dict), `tests/unit/test_urban_heat_source_pins.py:218-235`, `tests/unit/test_maintenance_service.py:418`. Tests: `test_upstreams_helpers.py`.

**Interfaces — Produces:**
- `_heat_keys`: `DENSITY_KEY, LAND_SHARE_KEY, LCZ_KEY, VULNERABLE_KEY, DEPENDENCY_KEY` (public; `urban_heat`'s private copies deleted). Every heat indicator's code hash moves once (accepted).
- `_age_structure` gains today's `urban_heat._age_year/_age_part/_age_identity/_age_files/_age_source/_age_bands` as `age_year`, `part`, `identity`, `country_files(countries, year, base, *, cache_catalog_path, cache_enabled, force, pinned)`, `source(selector, year, iso3, pin, files)`, `read(ctx, countries, year, sources, acquisition) -> tuple[tuple[NDArray, dict] | None, dict[str, Any]]` returning the bands and the `worldpop` details (the caller puts them under `details["worldpop"]`, so the module writes no heat details). It raises `SourcePinUnavailable(URBAN_HEAT_DATASETS["age_structure"])` itself (no `dataset` knob: it never varies). `part(iso3)` is the source-part naming that goes with the pins. Trade-off ledgered: pin plumbing lives with the WorldPop age product; heat is its only caller today.
- `_upstreams.grid_cells(result) -> list[Any]` (the `grid_cell` filter) and `_upstreams.population_by_cell(result) -> dict[str, float]` (observations whose value is not None; missing cells left out, as `sample_point` needs) — replace `urban_heat._cells/_population/_people` (urban does `.get(id, 0.0)`), the copies in `custom_areas`, `greenness`, `sample_point` (both `_load_grid_cells` and the population dict), and `urban_heat.py:789-790`. No `cell_geometries` (a one-line comprehension).
- `_urban_heat_legacy.INPUT_COLUMNS` (today's `_LEGACY_INPUTS`, from `_heat_keys`).
- `urban_heat._DATASETS` deleted; callers use `pins.URBAN_HEAT_DATASETS`.
- `_urban_heat_legacy` imports `urban_heat` only under `TYPE_CHECKING`.

- [ ] Step 1: failing tests — `test_grid_cells_are_the_grid_cell_features`; `test_population_by_cell_leaves_out_missing` (two cells, one without an observation → absent); update `test_urban_heat_source_pins.py`, `test_maintenance_service.py` to the new names.
- [ ] Step 2: RED. Step 3: move code. Step 4: GREEN; source pins and age identities unchanged (same digests, names only moved); gates.
- [ ] Step 5: commit `refactor(heat): age files in _age_structure, grid cells in _upstreams; no shared privates`.

### Task 6: Kept monthly means, one mechanism for CHELSA and MODIS (finding 7)

**Files:** Modify `src/ghsci/loaders/_artifact_cache.py` (add `kept_values`), `src/ghsci/imagery/chelsa.py:47-105` (`kept_monthly_tasmax` uses it), `src/ghsci/imagery/modis.py:117-149` (delete `kept`), `src/ghsci/loaders/builtins/heat_season.py:10-11` (docstring) and `:149-170`. Tests: `tests/unit/test_artifact_cache*.py` (the file holding cache tests), `tests/unit/test_heat_season_loader.py:63,124` (patch `modis.search` and `modis.monthly_day_max` instead of `modis.kept`), `tests/unit/test_imagery_modis.py:197-207` (calls `modis.kept` directly: deleted — `kept_values` tests cover it), CHELSA tests unchanged.

**Interfaces — Produces:**
- `_artifact_cache.kept_values(*, cache_dir: Path | None, catalog_path: Path | None, cache_enabled: bool, key: str, kind: str, member: str, producer: str, version: str, input_manifest: dict[str, Any], read: Callable[[], list[float]], check: Callable[[list[float]], list[float]]) -> list[float]` — CHELSA's logic with one fix: no `cache_dir` or cache off → `check(read())`, nothing written; else `get_or_build_cached_at(cache_enabled=True, landing_dir=cache_dir/key[:16], members=[member], …)` whose build writes `check(read())` (checked before writing), and `check` again on the read-back values. Only a failing *read-back* of an existing kept file (bad JSON or `check` fails) is rebuilt once with `force=True`; a failing build raises at once (today CHELSA's try wraps the build too, so an empty MODIS month would read MODIS twice).
- CHELSA: `kept_monthly_tasmax` = `kept_values(..., kind="chelsa_monthly_tasmax", read=lambda: monthly_tasmax(region), check=checked)`, its key unchanged (`canonical_digest({"chelsa": VERSION, "region": …})`), `member="tasmax.json"` (today's `_KEPT`), `input_manifest={"release": VERSION}`, so kept CHELSA files still hit.
- MODIS: `heat_season._monthly` = `kept_values(cache_dir=p.fetch_cache_dir/"modis_season", catalog_path=p.fetch_cache_catalog_path, cache_enabled=p.fetch_cache_enabled, key=canonical_digest({"modis": COLLECTION, "year", "region": wkb_hex, "crs", "scale_m"}), kind="modis_monthly_day_max", member="monthly.json", read=lambda: monthly_day_max(search(...), ...), check=<12 finite values>)`.
- Context, not in scope: Task 6 is the first to use `fetch_cache_catalog_path`/`fetch_cache_enabled`; the product never sets `heat_season`'s `fetch_cache_dir` (only `ghsci.testing.legacy_runs:228`), so the season is read every apply; ledger it for slice 4's heat_season-time investigation.

- [ ] Step 1: failing tests (on `kept_values`, no network) — `test_kept_values_read_once` (counting `read`, two calls → one read, catalogue has the artifact); `test_kept_values_cache_off_writes_nothing` (no files under `cache_dir`); `test_kept_values_no_cache_dir_reads_each_time`; `test_a_damaged_kept_file_is_read_again`; `test_a_failing_read_is_not_retried` (read raises `ValueError` → raised, `read` called once). MODIS tests fake `modis.search` (STAC) and `monthly_day_max`.
- [ ] Step 2: RED. Step 3: implement; switch CHELSA and MODIS; rewrite the two `test_heat_season_loader` patches. Step 4: GREEN; CHELSA tests unchanged; gates.
- [ ] Step 5: commit `refactor(heat): one kept-monthly-means mechanism for CHELSA and MODIS`.

### Task 7: Test-only parity code out of the product package (finding 5)

**Files:** `git mv src/ghsci/imagery/legacy_reference.py src/ghsci/testing/legacy_reference.py`; `git mv src/ghsci/imagery/parity_stats.py src/ghsci/testing/parity_stats.py`; update imports in `src/ghsci/testing/legacy_runs.py`, `tests/unit/test_parity_stats.py`, `test_legacy_reference.py`, `test_legacy_heat_method.py` (uncommitted: edit, do not stage), `tests/integration/test_legacy_heat_index_live.py`, `test_heat_layers_live.py`, `_legacy_heat_live.py`, `test_legacy_runs.py`, the moved `legacy_reference.py:8,24` itself (`from ghsci.imagery import parity_stats` → `ghsci.testing`), `testing/urban_heat_vulnerability_index.ipynb:18-19,53`; `pyproject.toml:275,672,677`; `testing/README.md:19`; current docs that name the old paths (not `docs/superpowers/plans/` — history stays).

**Interfaces:** `ghsci.testing.legacy_reference`, `ghsci.testing.parity_stats`; `_SOURCE_DIR` stays `parents[3]/"tests"/"fixtures"/"legacy_ee"` (same depth).

- [ ] Step 1: `test_reference_dir_exists` importing from `ghsci.testing.legacy_reference` (RED).
- [ ] Step 2: move, update imports, pyproject, README, docs. Step 3: GREEN; `grep -rnF -e "imagery.legacy_reference" -e "imagery.parity_stats" -e "imagery import legacy_reference" -e "imagery import parity_stats" src tests scripts testing docs --exclude-dir=plans` → nothing; gates.
- [ ] Step 4: commit `refactor(heat): parity tooling lives in ghsci.testing`.

### Task 8: Re-review

- [ ] Fresh reviewer on `21dd1870..HEAD`, same brief as the 2026-12-11 review. Critical/important → fix test-first; repeat until none. Minor findings → ledger as deferred, listed to the owner.
