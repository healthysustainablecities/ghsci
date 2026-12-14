# Urban heat, slice 1: port the open replica, check the assets, profile Turin — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bring the replica's legacy-heat modules from `feat/heat-legacy-replica` onto main, unwired and invisible to users, add the optional USGS credential, then measure whether `legacy_open` fits its Turin budget and whether `GUHVI/*` are readable.

**Architecture:** A pure port. Modules land under `src/ghsci/imagery/` and `src/ghsci/loaders/builtins/` with their tests. Nothing calls them from production code, and no loader, setting the user sees, or published slug changes. Two throwaway scripts (asset check, profile) live in the scratchpad and produce a report, not code.

**Tech Stack:** Python 3.12, numpy, rasterio, shapely, httpx, pydantic v2, earthengine-api (already on main), pytest, ruff, mypy --strict.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§7 slice 1; §4 Sources and USGS; §6.8 Speed; §6.9 pass values). Later slices (2-6) get their own plans after this slice's report, because the profile and the asset check decide them.

## Global Constraints

- New branch from main; the replica branch is nine heat PRs behind. Branch name `feat/heat-legacy-open-port`.
- "Port, renamed to `legacy_open`": wherever the replica's code or tests name its **method** `legacy_ee`, it becomes `legacy_open`. `tests/fixtures/legacy_ee/` (legacy's Earth Engine runs) and references to ADR 0019 keep their names.
- The branch's `imagery/earth_engine.py` becomes `imagery/ee_emulation.py` (main already has `imagery/earth_engine_client.py`, the real client).
- Ported modules import `Grid` from `ghsci.imagery.grid` (main moved it; the branch imports it from `read`).
- Main's versions win wherever main moved on: `chelsa`, `_age_structure`, `read`, `zonal`, `sentinel2` except the one rename. `block_means` stays deleted.
- USGS credential: `GHSCI_USGS__USERNAME`, `GHSCI_USGS__M2M_TOKEN`; optional; server-side only; never printed or logged; masked in every dump but the worker transport, as the replica's secret was.
- No user-visible change: no settings form field, no i18n string, no loader, no slug, no schema baseline change for `ProjectConfig`.
- Parity = `|ours − legacy| ≤ 1e-4 · max(1, |legacy|)` per cell (spec §6.9). Not tested in this slice.
- Budget (spec §6.8), Turin, empty caches: `legacy_open` ≤ 10 min first run, ≤ 1 min rerun.
- Earth Engine calls (the asset check) run only on the owner's word. Local secrets reach scripts only through the environment.
- Stage specific files; never `git add -A`. Never stage `docs/architecture/METHODOLOGY_DECISIONS.md`.
- Quality gates per task: `ruff check`, `ruff format --check`, `mypy --strict src/ghsci` on touched files, through the project `.venv`.
- Push and PR only on the owner's words.

## Review Focus

1. A missing USGS credential (one of the two set, or neither): the code must fall back to surface-reflectance albedo, never fail or half-authenticate. → Task 3 test `test_usgs_credentials_need_both`.
2. A secret leaking through `model_dump`, `repr` or a log line. → Task 3 test `test_usgs_token_masked_in_dump`.
3. A GRDI file that is present but not GRDI v1 (wrong bytes): must raise, not pass as deprivation. → Task 5 test (ported) `test_verified_refuses_other_bytes`.
4. Renaming `landsat._NOT_CLEAR` etc. breaking main's own callers (green, `hot_season.py`, the 40 m live test). → Task 1 runs the green and heat unit suites and collects the 40 m live test.
5. A ported module silently importing a branch-only name that main renamed or deleted (`block_means`, `read.Grid`, `national_files`' old signature). → every task's `mypy --strict` + `pytest --collect-only` on the live tests in Task 7.

---

### Task 0: Branch from main

**Files:** none in `src`.

- [ ] **Step 1:** From the main checkout, create the worktree with the harness's native worktree tool (branch `feat/heat-legacy-open-port`, base `main`). Then bring the design and this plan: `git checkout feat/heat-legacy-replica -- docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md docs/superpowers/plans/2026-12-10-urban-heat-slice-1-port-and-profile.md`.
- [ ] **Step 2:** `make install-dev && make test-fast > $WS/baseline.log 2>&1; tail -5 $WS/baseline.log`. Expected: passes, or only the known pre-existing failure `test_indicator_listing_reflects_computed_status`. Anything else: stop and report.
- [ ] **Step 3:** Commit the two docs: `git add docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md docs/superpowers/plans/2026-12-10-urban-heat-slice-1-port-and-profile.md && git commit -m "docs(heat): design and slice-1 plan for heat on Earth Engine"`.

`$WS` below = this plan's workspace (printed by `sdd-workspace`), for logs.

### Task 1: Shared imagery names (landsat, sentinel2, lcz)

**Files:**
- Modify: `src/ghsci/imagery/landsat.py` (constants public; add `EARTH_SEARCH_URL`, `_landsat_8_scene`, `_earth_search`, `listed_by_usgs`, `missing_from_planetary` from the branch; **keep** `items_by_id`, keep `from ghsci.imagery.grid import Grid`)
- Modify: `src/ghsci/imagery/sentinel2.py` (`_level` → `stored_level`, all callers)
- Modify: `src/ghsci/imagery/lcz.py` (`_RANK` → `RANK`, with the branch's comment line)
- Modify: `tests/integration/test_urban_heat_40m_live.py:101-113` (public names)
- Test: `tests/unit/test_imagery_landsat_listing.py` (new; the two `missing_from_planetary` tests from the branch's `tests/unit/test_imagery_heat_inputs.py:~515-555`)

**Interfaces:**
- Produces: `landsat.NOT_CLEAR`, `ST_SCALE`, `ST_OFFSET`, `SR_SCALE`, `SR_OFFSET`, `KELVIN`, `ALBEDO_WEIGHTS`, `ALBEDO_CONSTANT`, `ALBEDO_DIVISOR`, `RES_M`, `lattice(item)`; `listed_by_usgs(bbox, start, end) -> list[dict]`; `missing_from_planetary(bbox, start, end, items, listed=None) -> list[str]`; `sentinel2.stored_level(item, asset, res) -> int | None`; `lcz.RANK`.

- [ ] **Step 1:** Copy the two branch tests into `tests/unit/test_imagery_landsat_listing.py` (`git show feat/heat-legacy-replica:tests/unit/test_imagery_heat_inputs.py`, the tests calling `landsat.missing_from_planetary`), plus one new test `test_public_names_keep_values`: `assert landsat.NOT_CLEAR == 0b1001_1111 and landsat.ST_SCALE == 0.00341802 and landsat.ALBEDO_DIVISOR == 1.016 and lcz.RANK[0] != lcz.RANK[0]` (NaN for no zone) `and callable(sentinel2.stored_level)`.
- [ ] **Step 2:** `.venv/bin/pytest tests/unit/test_imagery_landsat_listing.py -v`. Expected: FAIL, `AttributeError` on `missing_from_planetary` / `NOT_CLEAR`.
- [ ] **Step 3:** Apply the renames and additions listed under Files. `git grep -n "_NOT_CLEAR\|_ST_SCALE\|_ST_OFFSET\|_SR_SCALE\|_SR_OFFSET\|_KELVIN\|_ALBEDO_\|sentinel2._level\|lcz._RANK\|\b_level(" -- src tests` must return nothing afterwards.
- [ ] **Step 4:** `.venv/bin/pytest tests/unit/test_imagery_landsat_listing.py tests/unit -k "landsat or sentinel2 or lcz or green or heat or levels" -q > $WS/t1.log 2>&1; tail -3 $WS/t1.log` and `.venv/bin/pytest --collect-only -q tests/integration/test_urban_heat_40m_live.py | tail -1`. Expected: all pass; collection succeeds. Then `.venv/bin/mypy --strict src/ghsci/imagery && .venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests`.
- [ ] **Step 5:** Commit: `git add src/ghsci/imagery/landsat.py src/ghsci/imagery/sentinel2.py src/ghsci/imagery/lcz.py tests/integration/test_urban_heat_40m_live.py tests/unit/test_imagery_landsat_listing.py <any caller of _level> && git commit -m "refactor(imagery): expose landsat, sentinel2 and lcz names the heat replica reads"`.

### Task 2: Earth Engine emulation (`ee_emulation.py`)

**Files:**
- Create: `src/ghsci/imagery/ee_emulation.py` (branch `src/ghsci/imagery/earth_engine.py`, verbatim except module name, docstring method name, and `Grid` import if any)
- Test: `tests/unit/test_imagery_ee_emulation.py` (branch `tests/unit/test_imagery_earth_engine.py`, imports repointed)
- Copy if absent on main: the `sentinel` helper the test imports from `tests/_support` (check `git show main:tests/_support/` first; extend main's, never replace it)

**Interfaces:**
- Produces: `ee_emulation.Layer`, `Points`, `simplified(geometry)`, `mode_pyramid`, `pyramid_factor`, and the rest of the branch module's public names, unchanged.

- [ ] **Step 1:** Copy the test file with `from ghsci.imagery.ee_emulation import (...)`.
- [ ] **Step 2:** `.venv/bin/pytest tests/unit/test_imagery_ee_emulation.py -q`. Expected: FAIL, `ModuleNotFoundError: ghsci.imagery.ee_emulation`.
- [ ] **Step 3:** Create the module from the branch file.
- [ ] **Step 4:** Same pytest → PASS; mypy/ruff on the new files clean.
- [ ] **Step 5:** Commit `feat(imagery): Earth Engine emulation for the heat replica (unwired)`.

### Task 3: USGS client and its optional credential

**Files:**
- Create: `src/ghsci/imagery/usgs.py` (branch file; method-name mentions → `legacy_open`)
- Modify: `src/ghsci/settings/deployment.py` — new `UsgsSettings` model and `DeploymentConfig.usgs: UsgsSettings = UsgsSettings()`
- Test: `tests/unit/test_imagery_usgs.py` (branch), `tests/unit/test_settings_usgs.py` (new)
- Modify: `docs/DEPLOY.md` (one paragraph: the two variables, optional, what happens without them)

**Interfaces:**
- Produces:
  - `class UsgsSettings(BaseModel)`, `extra="forbid"`: `username: str | None = None`, `m2m_token: TransportableSecret | None = None`, empty-string-is-unset validator as `EarthEngineSettings` has; `def credentials(self) -> tuple[str, str] | None` (both or `None`).
  - `usgs.Session(username, token, *, client=None)`, `usgs.season_scenes(...)`, `usgs.named(item)`, as on the branch.

- [ ] **Step 1:** Write `tests/unit/test_settings_usgs.py`:

```python
def test_usgs_credentials_need_both(monkeypatch):
    monkeypatch.setenv("GHSCI_USGS__USERNAME", "someone")
    monkeypatch.delenv("GHSCI_USGS__M2M_TOKEN", raising=False)
    assert DeploymentConfig().usgs.credentials() is None
    monkeypatch.setenv("GHSCI_USGS__M2M_TOKEN", "secret-value")
    assert DeploymentConfig().usgs.credentials() == ("someone", "secret-value")

def test_usgs_empty_env_is_unset(monkeypatch):
    monkeypatch.setenv("GHSCI_USGS__USERNAME", "")
    monkeypatch.setenv("GHSCI_USGS__M2M_TOKEN", "")
    assert DeploymentConfig().usgs.credentials() is None

def test_usgs_token_masked_in_dump(monkeypatch):
    monkeypatch.setenv("GHSCI_USGS__USERNAME", "someone")
    monkeypatch.setenv("GHSCI_USGS__M2M_TOKEN", "secret-value")
    config = DeploymentConfig()
    assert "secret-value" not in config.model_dump_json()
    assert "secret-value" not in repr(config)
```

  Plus copy `tests/unit/test_imagery_usgs.py` from the branch.
- [ ] **Step 2:** Run both files. Expected: FAIL (`AttributeError: usgs` on config; `ModuleNotFoundError` for `ghsci.imagery.usgs`).
- [ ] **Step 3:** Add `UsgsSettings` beside `EarthEngineSettings` in `deployment.py`, mask the token exactly as the existing `TransportableSecret` fields are masked; copy `usgs.py`. If a deployment-config schema/baseline test exists (`git grep -n "DeploymentConfig" tests/unit | grep -i "schema\|baseline"`), regenerate that baseline by its documented command.
- [ ] **Step 4:** Run both files → PASS; `make test-unit > $WS/t3.log 2>&1; tail -3 $WS/t3.log` → passes; mypy/ruff clean.
- [ ] **Step 5:** Commit `feat(settings): optional USGS credential for heat's open albedo` (settings, usgs.py, both tests, DEPLOY.md).

### Task 4: MODIS season and legacy inputs

**Files:**
- Create: `src/ghsci/imagery/modis.py`, `src/ghsci/imagery/legacy_heat_inputs.py` (branch files; imports → `ee_emulation`, `grid.Grid`; method name → `legacy_open`)
- Test: `tests/unit/test_imagery_modis.py`, `tests/unit/test_imagery_legacy_heat_inputs.py` (branch files, imports repointed)

**Interfaces:**
- Consumes: Task 2 `ee_emulation.Layer/Points/simplified/mode_pyramid/pyramid_factor`; Task 1 `lcz.RANK`.
- Produces: `modis.search(bbox, year)`, `modis.monthly_day_max(...)`, `modis.kept(...)`, `modis.season(monthly, year) -> tuple[str, str]`; `legacy_heat_inputs.zone_rank`, `nearest`, `deprivation`, `land_share`, `on_lattice`.

- [ ] **Step 1:** Copy the two test files.
- [ ] **Step 2:** Run them. Expected: FAIL, `ModuleNotFoundError`.
- [ ] **Step 3:** Copy the two modules.
- [ ] **Step 4:** Run → PASS; mypy/ruff clean.
- [ ] **Step 5:** Commit `feat(imagery): MODIS season and legacy heat inputs (unwired)`.

### Task 5: Satellite readers, index arithmetic, population, water polygons, GRDI check

**Files:**
- Create: `src/ghsci/imagery/legacy_heat.py`, `src/ghsci/imagery/legacy_heat_index.py` (its test imports `legacy_heat`), `src/ghsci/loaders/builtins/_heat_population.py`, `src/ghsci/loaders/builtins/_legacy_heat_files.py` (branch files, adapted as in Global Constraints)
- Modify: `src/ghsci/loaders/builtins/_grdi.py` — add `verified(root: Path, layer: str) -> Path` from the branch (sha256 against `LAYERS`; main's `LAYERS` already holds `(file, sha256)` per layer, the shape `verified` unpacks). Nothing else of the branch's `_grdi` (no Earthdata download: spec §4).
- Test: `tests/unit/test_imagery_legacy_heat.py`, `tests/unit/test_imagery_legacy_heat_index.py`, `tests/unit/test_heat_population.py`, `tests/unit/test_legacy_heat_files.py` (branch), `tests/unit/test_grdi_verified.py` (new: the branch's `verified` tests if any, else the two below)

```python
def test_verified_returns_the_file(tmp_path):  # write bytes whose sha256 is patched into LAYERS
    ...
    assert _grdi.verified(tmp_path, layer) == tmp_path / name

def test_verified_refuses_other_bytes(tmp_path):
    (tmp_path / name).write_bytes(b"not grdi")
    with pytest.raises(ValueError, match="is not GRDI"):
        _grdi.verified(tmp_path, layer)
```

**Interfaces:**
- Consumes: Task 1 landsat/sentinel2 names; Task 2 emulation; Task 4 inputs.
- Produces: `legacy_heat.grids(region, buffer, crs) -> dict[str, Points]`, `legacy_heat.imagery(landsat_items, sentinel2_items, grids, *, blocks, check, toa_items=None, resolve=None)`, `legacy_heat.unmeasured(region, area_km2, year) -> str | None`, `DEGREE_KM`, `LANDSAT_PLATFORM`, `NORTHERNMOST_DEG`, `FIRST_YEAR`; `_heat_population.density_on`, `age_on`, `people_in`, `age_figures`; `_legacy_heat_files.water_polygons(ctx) -> tuple[str, str]`; `_grdi.verified`; `legacy_heat_index.index(...) -> Index`, `INPUTS`, `SUB_INDICES`, `input_range`, `score`, `masked_mean`, `weighted_quantile`, `classify`, `covered`, weighting unchanged (spec §6.1: the code is the description).
- `legacy_heat.unmeasured`'s refusal text ends "Use the reviewed method there" today: leave it in this slice (it is only returned, never shown); slice 3 rewords it (spec §6.3).

- [ ] **Step 1:** Copy/write the five test files.
- [ ] **Step 2:** Run. Expected: FAIL, missing modules / `verified`.
- [ ] **Step 3:** Copy the modules; add `verified`. `_legacy_heat_files` uses main's `_artifact_cache` API: if a call differs from main's (`git grep -n "def get_or_build_cached\|def durable_base" main -- src/ghsci/loaders/_artifact_cache.py`), adapt to main's.
- [ ] **Step 4:** Run → PASS; then `make test-unit > $WS/t5.log 2>&1; tail -3 $WS/t5.log`; mypy/ruff clean.
- [ ] **Step 5:** Commit `feat(heat): legacy satellite readers, index arithmetic, population on legacy's grids, water polygons, GRDI check (unwired)`.

### Task 6: Comparison with legacy's runs

**Files:**
- Create: `src/ghsci/imagery/legacy_reference.py`, `src/ghsci/imagery/parity_stats.py` (verbatim: its sha256 is pinned by its test)
- Modify: `pyproject.toml` — the branch's two entries for `parity_stats.py`: the ruff exclude (branch `pyproject.toml:279`) and the mypy override with its comment (branch `:672-674`)
- Test: `tests/unit/test_legacy_reference.py`, `tests/unit/test_parity_stats.py` (branch)

**Interfaces:**
- Consumes: Task 5 `legacy_heat_index.SUB_INDICES`, `Index`; Task 2 `Points`.
- Produces: `legacy_reference.REFERENCE_CITIES`, `has_reference`, `reference_region`, `legacy_cells`, `cells_frame`, `cell_keys`, `compare_heat(...)`, `compare_green(...)`; `parity_stats.continuous`, `classes`, `ccc`, `kappa`, `decide`.

- [ ] **Step 1:** Copy the two tests.
- [ ] **Step 2:** Run → FAIL, missing modules.
- [ ] **Step 3:** Copy the modules and the pyproject entries.
- [ ] **Step 4:** Run → PASS (the sha256 test passes only if `parity_stats.py` is byte-identical); mypy/ruff clean.
- [ ] **Step 5:** Commit `feat(heat): comparison with legacy's Earth Engine runs (unwired)`.

### Task 7: Live tests that need only this slice

**Files:**
- Create: `tests/integration/_legacy_heat_live.py`, `tests/integration/test_legacy_heat_imagery_live.py`, `tests/integration/test_legacy_heat_inputs_live.py`, `tests/integration/test_legacy_heat_usgs_live.py` (branch files)
- Adapt: `test_legacy_heat_inputs_live.py:252` to main's `_age_structure.national_files(iso3, year, *, base, cache_catalog_path, cache_enabled, force)`; `test_legacy_heat_usgs_live.py:47` to `DeploymentConfig().usgs.credentials()`; `heat_probe`/branch heat-loader imports, if any remain, are removed with their test (record which).
- Not in this slice: `test_legacy_heat_index_live.py` (imports `testing.legacy_runs`, slice 3).

- [ ] **Step 1:** Copy and adapt.
- [ ] **Step 2:** `.venv/bin/pytest --collect-only -q tests/integration/test_legacy_heat_*_live.py | tail -2`. Expected: collected, 0 errors; live markers skip them in `make test-fast`.
- [ ] **Step 3:** `make test-fast > $WS/t7.log 2>&1; tail -5 $WS/t7.log` → same result as the Task 0 baseline. `make lint && make type-check`.
- [ ] **Step 4:** Commit `test(heat): live checks of the legacy replica's inputs (open data)`.

### Task 8: Asset check (owner's word) and Turin profile — report, no commit

**Files:** scratchpad only: `$SCRATCH/heat_asset_check.py`, `$SCRATCH/heat_profile_turin.py`, `$SCRATCH/heat_slice1_report.md`.

- [ ] **Step 1 (owner's word first):** Ask the owner to allow the Earth Engine asset check. On yes, `heat_asset_check.py` initialises Earth Engine through `ghsci.imagery.earth_engine_client` with the deployment's credential (environment only) and calls `ee.data.getAsset` on `projects/ee-global-indicators/assets/GUHVI/SHDI`, `GUHVI/IMR`, `GUHVI/OpenStreetMap_GlobalCoastlines`, `GUHVI/POPD`; prints per asset `readable` + `updateTime`, or the error class. Expected output: four lines. Never print credentials.
- [ ] **Step 2:** `heat_profile_turin.py` mirrors the replica's driver (`git show feat/heat-legacy-replica:src/ghsci/loaders/builtins/_urban_heat_legacy.py`, `legacy_run`, lines 70-180) on main's modules, with Turin's region as earlier measurements took it (`CACHING.md:144`: the municipality geocoded through `ghsci.geocoding`, buffered 1,600 m; Turin is not a legacy reference city), year 2025, empty cache and block-store dirs under the scratchpad. Steps timed with `time.perf_counter`, in order: MODIS season (`modis.search` + `monthly_day_max` + `season`); Landsat search + `missing_from_planetary`; USGS (`usgs.season_scenes`, only if `DeploymentConfig().usgs.credentials()`); Sentinel-2 search; `legacy_heat.imagery` (Landsat and Sentinel-2 reads; record scene counts); inputs (`zone_rank`, ages via main's `_age_structure.national_files` + `_heat_population.age_on`, GRDI via `_grdi.verified` + `deprivation` if the operator copy exists, `water_polygons` + `land_share`); `legacy_heat_index.index`. Population: synthetic uniform people on Turin's cells is enough for timing (say so in the report). Run twice: empty caches, then warm. Output one JSON line: seconds per step, scenes per step, seconds per scene.
- [ ] **Step 3:** `.venv/bin/python $SCRATCH/heat_profile_turin.py > $SCRATCH/profile.json`. Expected: completes; first-run total vs 10 min, rerun vs 1 min.
- [ ] **Step 4:** Write `$SCRATCH/heat_slice1_report.md`: goal; built vs not built; asset results; profile table (step, seconds cold, seconds warm, scenes, s/scene) against the budget; recommendation (go to slice 2, or the options if far over budget, spec §6.8); the question for the owner: the absolute pass values for `legacy_open` (minimum CCC, maximum |bias|, minimum κ per output; baseline in spec §6.9).

### Task 9: Close the slice

- [ ] **Step 1:** Final whole-branch review per the execution skill.
- [ ] **Step 2:** Report to the owner (goal → built/not built → recommendation; numbers after). Ask whether to push and open the PR; do not push unasked.
