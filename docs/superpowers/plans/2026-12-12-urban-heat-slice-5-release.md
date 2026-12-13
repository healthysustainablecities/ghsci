# Urban heat slice 5 — release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Production heat runs legacy's method: a method setting (`legacy_ee` default, `legacy_open`), `heat_season` an upstream of every heat loader, `reviewed` deleted, slugs fed by the legacy loader, the other method's heat retired on a method change.

**Architecture:** The gate harness's wiring (`testing/legacy_runs.py:200-241`) moves into production provisioning and the resolver; the harness then sets `urban_heat.method`/`year` in the config and uses production's. Green's method field (`settings/green_space.py:17-43`, resolver `apply_resolution.py:753-783`, strings `i18n/app/es.json`) is the template. `heat_season` decides the season's year and the metric CRS once and writes both on its sentinel beside `window` and `scale_m`; the composites and `urban_heat` take them from there through `_legacy_study.season_params`, so all four agree by construction. Everything only `reviewed` used is deleted.

**Tech Stack:** Python 3.12, Pydantic, DuckDB, SvelteKit (schema-driven `ConfigForm`), pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` — §7 item 5, with §3 (upstream kind), §5 (default year), §6.2, §6.4, §6.5, §6.6.

## Global Constraints

- Method values `legacy_ee` (default) and `legacy_open`; heat's `reviewed` removed (spec §1, §8). Green's `reviewed` untouched.
- `legacy_open` is in: its method checks passed (42 tests on legacy's inputs, slice 4; owner 2026-12-11: checked by method, not by pass values).
- No compatibility for existing projects (owner, 2026-12-09); breaking projects is OK.
- Slug names stay (§6.4).
- Every heat loader stays `required=False`: a failed `heat_season` skips its dependants and the run ends partial; other layers and indicators go on (`orchestrator.py:20-30, 580-596`; ADR 0022 decision 5). Never `required=True` (fails the whole run).
- Credentials server-side only; never in params, details or pins.
- Every task ends green on `PATH="$PWD/.venv/bin:$PATH" make lint type-check` and `make test-fast`; Tasks 1, 4 and 7 also on `make test-pre-merge` and `pytest tests/e2e/test_reference_project_layout_parity.py`.
- Stage named files only; never `docs/architecture/METHODOLOGY_DECISIONS.md`.
- Earth Engine live tests only on the owner's word.
- One PR after slice 6, on the owner's word. Adversarial review after the slice. ADR 0025 and the method review are slice 6.

## Decisions in this plan (my calls; the first three change what users see)

- **Season year when the project sets none** (spec §5; today's setting promises it, `settings/urban_heat.py:28`): the latest season that has ended. `heat_season` starts at `min(default_year, today.year)` (`default_year` = the project's `target_year`, which may be up to 2100, `project_config.py:126`) and steps back while that season has not ended — at most two steps, one MODIS read each; a year Y is skipped unread while today < Y-05-01 (no season of Y can have ended, and `modis.search` needs all twelve months of Y-1, `modis.py:46-64`) (a December–March season seen in February has two unfinished seasons, `imagery/modis.py:110-118`). A year the user sets never moves (refused as today). The found year is kept in the pin, so a project prepared before its target season ends keeps the earlier season until "Check for source updates".
- **Unset `metric_crs` (the default) = the region's UTM zone**, `resolve_metric_crs(region_4326, p.metric_crs)` (`roi/_geometry.py:806`), as `open_space.py:691` does. The reviewed path took the zone from the buffered region (`urban_heat.py:593`); the region gives the same zone except near a zone edge.
- **Reset without a reset.** Stored drafts lose the five removed keys through `settings.draft.normalize_draft` (`_OBSOLETE_URBAN_HEAT_KEYS`, `draft.py:49,94`); `method` needs no healing (it never existed; `extra="forbid"`). Stored heat values from `reviewed` are retired by §6.2's check: a reviewed run's details hold no `method` (`urban_heat.py:582-587`; runner adds only `loader_code_version`, `runner.py:520-524`), and missing counts as different. Every project's data phase shows "settings changed" once after deploy.
- **The method field is `advanced`**, like green's; `year` already is (`settings/urban_heat.py:26`), so the heat section has only advanced fields and shows both directly, with no Advanced fold (`settings-forms.spec.ts:31-34`).
- **The download store's root is `ApplyPaths.cache_root` / `deployment.cache.dir`** (`run_launcher.py:62,137`); `climate_cache_dir` goes. `heat_season` reads `cache_root / "modis"`, `urban_heat` `cache_root`.
- **`chelsa.py` deleted**; `SEASON_MONTHS` and `hottest_start_month` move into `imagery/modis.py`, their tests (`test_imagery_heat_inputs.py:38-41`) with them.
- **A season counts as ended the day after its last month** (spec §5). Late scenes of a January–April season may still be entering the catalogues in early May; the composites then pin what exists until "Check for source updates". Recorded for slice 6's method review, not handled here.
- **One `urban_heat` source row, its citation refreshed in place.** `register_or_get_source` gains the refresh: an existing row of the same slot and version gets the new citation (`source_catalog.py:64-73` returns it unchanged today). Provisioning passes the current method's citation, so existing projects lose CHELSA on the next apply and every reader that takes one row (`assets.py:421-423`, `about.py:75-79`) stays right. Green's single row (`apply_provisioning.py:444-451`) is the pattern; no per-method rows. A report of an older generation shows the current method's credit after a switch; accepted.
- **`heat_season` is not a map layer**: no `api/layer_registry.py` or `layerCatalog.ts` entry (spec §6.6 names them; the manifest iterates `LAYER_REGISTRY`, `layers_service.py:337`, and the season has no raster).

## Review Focus

1. Project with no `metric_crs` (the default): heat runs in the region's UTM zone; all four heat loaders use it — Task 1 tests.
2. Target year = the current year, season not ended (default `target_year: 2026`, `svelte/.../defaults.ts:164`), including a December–March season seen in February and a target year in the future: heat runs on the latest ended season — Task 1 tests.
3. Method A → B where B's `heat_season` fails: no heat value from A stays current — Task 2 tests; the run ends partial and the rest goes on — the orchestrator's own optional-loader tests (`tests/integration/test_orchestrator.py`) plus Task 1's flag test.
4. Deployment with no Earth Engine credential under the default: `heat_season` raises `EarthEngineUnavailable` (`earth_engine_client.py:48-89`), a loader failure like (3).
5. Data page under `legacy_ee`: Landsat credited to Landsat on Earth Engine; the GUHVI assets, LCZ, WorldPop, water and MODIS listed — Task 5 tests.

---

### Task 1: Method setting, production wiring, season year and CRS

**Files:**
- Modify:
  - `src/ghsci/settings/urban_heat.py` (`method`; the five fields out; `year`'s description, `:28`: "Empty: the latest hot season that has ended, up to the target year"), `settings/draft.py:49`
  - `orchestration/resolver/apply_resolution.py`: heat branch `:803-861` (adds `HeatSeasonLoader`; passes `method` to all four; `year` only if set, else `default_year = target_year`, both to `heat_season` only; `metric_crs` only if set, to `heat_season` only; `fetch_cache_dir = Path(cache_root) / "modis"`, since the settings-only path passes the string `"<cache>"`, `:276-278`, wrapped as `:855` does); `_SETTINGS_ONLY_IDS` `:185-201` gains `heat_season`; `climate_cache_dir` parameter → `cache_root`
  - `apply_provisioning.py`: registers the `heat_season` source (the harness's row, `legacy_runs.py:211-224`)
  - `launch/run_launcher.py`, `workflow/phase_thunks.py:663`, `orchestration/worker.py:146`: pass `cache_root`
  - `indicators/config.py:116-117`: drop the two seeds
  - `loaders/builtins/heat_season.py`: `year: int | None = None`, `default_year: int | None = None` (validator: exactly one), `metric_crs: str | None = None`. `resolve_runtime_params` resolves the CRS (it needs only the region). The selector holds `year` or `default_year` as given, plus the resolved CRS, and `_source`'s `source_key` is that same selector of the params as given (the runner requires it, `runner.py:896-904`), never of the year found; tag `heat_season_v2`, so gate-era pins (no year or CRS in their metadata) are not reused. `_source` finds the year as decided above and stores it in the pin's metadata; `derive` copies it and the CRS onto the sentinel.
  - `loaders/builtins/_layer_roles.py`: `season_of(result) -> dict[str, Any]` (the sentinel's attributes) replaces `window_of` and `scale_of`
  - `loaders/builtins/_legacy_study.py:38-50`: `season_params(upstreams, *, method, owner)` returns `{"window", "legacy_scale_m", "metric_crs", "year"}`; the `metric_crs` argument and its refusal go (callers `_hot_season_legacy.py:49-50`, `_urban_heat_legacy.py:87-88`)
  - `hot_season.py`, `urban_heat.py`: `HEAT_SEASON` from `optional_upstream_loaders` to `upstream_loaders`; `HotSeasonParams.year` (`hot_season.py:88`), `UrbanHeatLoaderParams.year` (`urban_heat.py:152`) and both `metric_crs` become `None`-defaulted, filled by `season_params` (validated before the merge today, `_hot_season_legacy.py:48`, `urban_heat.py:421`). mypy: the legacy paths take `year`/`metric_crs` from `season_params` (typed `int`/`str`); the reviewed path, deleted in Task 4, narrows with `assert p.year is not None` at its reads (`hot_season.py:221,241`; `urban_heat.py:311,444,452,480,490,508`; `_urban_heat_legacy.py:133,135,300` move to `season_params`' values), so `make type-check` passes after Task 1
  - `testing/legacy_runs.py:78-80` (`window_of`/`scale_of` → `season_of`) and `:200-241`: its own registration and wiring deleted; the config sets `urban_heat.method` and `urban_heat.year`
  - `src/ghsci/i18n/app/{es,es.review}.json:212-238`: the five fields' `schema.UrbanHeatConfig.*` keys out; `method.title`, `method.description`, `method.option.legacy_ee`, `method.option.legacy_open` in; `year.description` reworded to match
  - `docs/architecture/specs/loaders/{heat_season,landsat_hot_season,s2_hot_season,urban_heat}.md` front matter (spec §6.6: with the code that changes each); `docs/architecture/CONFIGURATION_REFERENCE.md:107`
- Regenerate: schema baseline (command in `tests/unit/config/test_schema_baseline_parity.py:30-33`), `make generate-api`
- Tests this task breaks, fixed here: `test_hot_season_layers.py:420`, `tests/unit/assets/test_impact.py:236-256`, `tests/unit/assets/test_asset_graph.py:81-98` (loader set gains `heat_season`), `test_urban_heat_indicators.py:209`, `test_urban_heat_loader.py:851-931`, `test_legacy_study.py:50-66`, the season fixtures of `test_urban_heat_legacy.py:69` and `test_hot_season_legacy_routes.py:69` (+ `metric_crs`, `year`), `test_hot_season_legacy_routes.py:102-106` (unset CRS now runs), `test_heat_season_loader.py:12,150-163,175-181` (`season_of`; selector; EPSG:3857 now refused by the coverage check — use EPSG:3003, which covers the test region in zone 32, `tests/_support/sentinel2.py:42`), `test_worker_ipc.py:320`, `test_resolver_uses_raster_grid_chain.py:178,1532-1542`, `test_gtfs_coverage_basis.py:100`, `test_custom_areas_add_up.py:394-400` (online set gains `heat_season`), `tests/integration/test_urban_heat_reapply.py` (ported to `legacy_open` with `HeatSeasonLoader` and stubbed reads; it runs the composites without a season today), `tests/e2e/test_reference_project_layout_parity.py:70-82,131` (runs heat under `legacy_open` with open stubs — no Earth Engine; stubs for `modis`, the Landsat/Sentinel-2 reads and `heat_inputs`), `svelte/tests/e2e/deterministic/settings-forms.spec.ts:23-43`
- New tests: `tests/unit/test_urban_heat_resolution.py` (`make_project_config` from `src/ghsci/testing/factories.py:86`; `resolve_apply_args` on a real backend, `_db.open_project_backend`, as `test_resolver_population_source.py:53-65` does; CRS as `CRSReference(id=...)`, `factories.py:123`), additions to `tests/unit/test_heat_season_loader.py` (its seams `_source(params, today, pin)`, `_resolved`, `_region`, `:37-75`), `tests/unit/config/` (draft)

**Interfaces:**
- Produces: `UrbanHeatConfig.method: Literal["legacy_ee", "legacy_open"] = "legacy_ee"`, `json_schema_extra={"x-ui": {"advanced": True, "enumNames": ["Legacy method on Earth Engine", "Legacy method on open data"]}}` (a list in `enum` order: `api/vocabulary.py:126-132` zips strictly). `season_of(result) -> dict[str, Any]` with keys `window`, `scale_m`, `metric_crs`, `year`. `season_params(upstreams, *, method, owner) -> dict[str, Any]`.

- [ ] **Step 1: Failing tests**

```python
# test_urban_heat_resolution.py
def test_heat_chain_runs_the_chosen_method():
    args = resolve_apply_args(make_project_config(urban_heat={"method": "legacy_open"}), ...)
    assert [c.__name__ for c in args.loader_classes][-4:] == [
        "HeatSeasonLoader", "LandsatHotSeasonLoader", "S2HotSeasonLoader", "UrbanHeatLoader"]
    for role in ("heat_season", "landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert args.params_by_role[role]["method"] == "legacy_open"
    assert "heat_season" in args.sources

def test_default_method_is_earth_engine():
    assert UrbanHeatConfig().method == "legacy_ee"

def test_year_and_crs_go_to_the_season_only():
    args = resolve_apply_args(make_project_config(metric_crs=None, target_year=2026), ...)
    assert args.params_by_role["heat_season"]["default_year"] == 2026
    assert "year" not in args.params_by_role["heat_season"]
    for role in ("heat_season", "landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert "metric_crs" not in args.params_by_role[role]
    for role in ("landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert "year" not in args.params_by_role[role]

def test_a_set_year_and_crs_reach_the_season():
    args = resolve_apply_args(make_project_config(metric_crs="EPSG:5635",
                                                  urban_heat={"year": 2024}), ...)
    p = args.params_by_role["heat_season"]
    assert p["year"] == 2024 and p["metric_crs"] == "EPSG:5635" and "default_year" not in p

def test_settings_identities_know_heat_season():
    assert loader_settings_identities(make_project_config())

def test_heat_season_is_an_upstream_of_every_heat_loader():
    for loader in (LandsatHotSeasonLoader, S2HotSeasonLoader, UrbanHeatLoader):
        assert "heat_season" in loader.__loader_spec__.upstream_loaders
        assert loader.__loader_spec__.required is False

# test_heat_season_loader.py (stubbed monthly means: NORTH peaks Jun-Sep, SOUTH Dec-Mar)
def test_a_year_not_yet_begun_is_not_read(): ...                   # default 2026, today 2026-02-01: no MODIS read for 2026
def test_unset_crs_is_the_regions_utm_zone(): ...                 # Turin region → EPSG:32632 in the selector
def test_default_year_steps_back_while_its_season_runs():          # NORTH, default 2026, today 2026-07-01
    assert pin_year(_source(params(default_year=2026), date(2026, 7, 1), None)) == 2025
def test_default_year_steps_back_twice_across_december():          # SOUTH, default 2026, today 2026-02-01
    assert pin_year(_source(params(default_year=2026), date(2026, 2, 1), None)) == 2024   # months=SOUTH fixture
def test_a_future_target_year_starts_this_year():                  # NORTH, default 2030, today 2026-12-12
    assert pin_year(_source(params(default_year=2030), date(2026, 12, 12), None)) == 2026
def test_a_set_year_never_moves():
    with pytest.raises(ValueError, match="has not ended"):
        _source(params(year=2026), date(2026, 7, 1), None)
def test_exactly_one_of_year_and_default_year():
    with pytest.raises(ValidationError): params(year=2024, default_year=2026)
    with pytest.raises(ValidationError): params()
def test_the_sentinel_holds_year_and_crs(): ...                    # derive → season_of(result) has year 2025, metric_crs EPSG:32632

# test_legacy_study.py
def test_season_params_carry_the_seasons_year_and_crs():
    got = season_params({"heat_season": season_result(year=2025, metric_crs="EPSG:32632")},
                        method="legacy_open", owner="X")
    assert got["year"] == 2025 and got["metric_crs"] == "EPSG:32632"

# tests/unit/config
def test_old_heat_draft_heals():
    draft = normalize_draft({"urban_heat": {"season": "fixed", "season_start_month": 6,
        "scale_m": 1000, "normalisation": "x", "min_land_share": 0.5, "year": 2024}})
    assert draft["urban_heat"] == {"year": 2024}
```

(`params`, `pin_year`, `season_result` = small helpers added beside the existing seams; the NORTH/SOUTH monthly means are a fixture patching the MODIS read, not a params field — `extra="forbid"`.)
- [ ] **Step 2: Run** `pytest tests/unit/test_urban_heat_resolution.py tests/unit/test_heat_season_loader.py tests/unit/test_legacy_study.py tests/unit/config -q` → FAIL.
- [ ] **Step 3: Implement** as in Files and Interfaces.
- [ ] **Step 4: Run** the tests; regenerate the baseline and API files; `make lint type-check test-fast test-pre-merge`, `pytest tests/e2e/test_reference_project_layout_parity.py`, `npm --prefix svelte run check`, the settings e2e spec → all green.
- [ ] **Step 5: Commit** `feat(heat): method setting; heat_season wired in production; season year and CRS from the season`.

### Task 2: Retire heat on a method change (§6.2)

**Files:**
- Modify: `apply_provisioning.py` (`provision_apply` `:234`, beside the GTFS retire `:525-536`)
- Test: `tests/unit/test_heat_method_change.py` (new)

**Interfaces:**
- Consumes: the current `heat_season` sentinel's `attributes_json["method"]` (`heat_season.py:277`, via the feature store's current features of type `heat_season`), `observation.list_current_observations(attribute_key=..., feature_type_slug="grid_cell", limit=1)`, `ingestion_run.get(run_id).details_json`, `observation.retire_current_observations_of_key`, `feature.retire_current_features_of_type`, `urban_heat.OBSERVATION_KEYS`.
- Produces: `_retire_heat_of_other_method(pb, method: str) -> bool`; `RETIRED_HEAT_KEYS = ("lst_c_cell", "albedo_cell", "ndvi_hot_cell", "ndbi_cell")` (reviewed's own-pixel keys, retired with the rest; Task 3 removes them from `OBSERVATION_KEYS`); `HEAT_FEATURE_TYPES = ("heat_season", "landsat_hot_season", "s2_hot_season")`.

- [ ] **Step 1: Failing tests**

```python
def test_a_b_a_a_retires_on_each_change_only(pb):
    write_heat(pb, method="legacy_ee")
    assert _retire_heat_of_other_method(pb, "legacy_open") is True
    assert no_current_heat(pb) and no_current_features(pb, HEAT_FEATURE_TYPES)
    write_heat(pb, method="legacy_open")
    assert _retire_heat_of_other_method(pb, "legacy_ee") is True
    write_heat(pb, method="legacy_ee")
    assert _retire_heat_of_other_method(pb, "legacy_ee") is False
    assert current_heat(pb)

def test_values_from_before_the_release_are_retired(pb):
    write_heat(pb, method=None, keys=(*OBSERVATION_KEYS, *RETIRED_HEAT_KEYS))
    assert _retire_heat_of_other_method(pb, "legacy_ee") is True
    assert no_current(pb, RETIRED_HEAT_KEYS)

def test_a_season_without_an_index_is_retired_on_a_change(pb):
    write_heat_layers(pb, method="legacy_ee")      # sentinel + composites, urban_heat failed
    assert _retire_heat_of_other_method(pb, "legacy_open") is True
    assert no_current_features(pb, HEAT_FEATURE_TYPES)

def test_no_heat_retires_nothing(pb):
    assert _retire_heat_of_other_method(pb, "legacy_ee") is False

```

(`write_heat`, `current_heat`, `no_current*` = helpers over the storage calls above, in the test file.)
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** as §6.2: the methods found = the current `heat_season` sentinel's `method` and, for the first current observation of any `OBSERVATION_KEYS` or `RETIRED_HEAT_KEYS` key, its run's `details_json.get("method")`; if any heat is current and any found method differs (missing included) → retire every `OBSERVATION_KEYS` and `RETIRED_HEAT_KEYS` key and the current features of `HEAT_FEATURE_TYPES`.
- [ ] **Step 4: Run** → PASS; `make lint type-check test-fast` → PASS.
- [ ] **Step 5: Commit** `feat(heat): retire the other method's heat on a method change`.

### Task 3: What heat publishes (§6.4)

**Files:**
- Modify: `indicators/builtins/urban_heat.py` (input kernels read the cell observation raw; sub-index/GUHVI/class kernels read `LEGACY_RESULT_KEYS`; `own_pixels`, `:408` `publication=None`, the own-pixel builder `:419-437` and its registration `:482-484`, `HEAT_INPUTS` scoring removed), `indicators/builtins/_params.py:155-165` (`HeatIndexParams` out), `indicators/metrics.py:46,120-137` (`_on_own_pixels` out), `indicators/builtins/_rollups.py:407-456` (only if it reads removed names), `loaders/builtins/_heat_keys.py` (`OWN_PIXELS` out; `LEGACY_RESULT_KEYS` and the input key names of `INPUT_COLUMNS` move in, `_urban_heat_legacy.py` imports them from there: the indicators' code hash follows imports, `_heat_keys.py:1-5`), `loaders/builtins/urban_heat.py:118-127` (`_own` keys out of `_CELL_KEYS`), `_urban_heat_legacy.py:45-46` comment, `docs/architecture/specs/loaders/urban_heat.md:12` (`_cell` keys out), indicator counts 225 → 221 in `README.md:19`, `docs/architecture/README.md:119`, `docs/architecture/17_API_DESIGN.md:919`, `docs/architecture/11_INDICATOR_CATALOG.md` (heat inputs, own-pixel slugs)
- Regenerate: `tests/fixtures/indicators/published_metrics.json` (dump `[m.model_dump(mode="json") for m in published_metrics()]`), `tests/unit/rollup_catalog_baseline.json` (`python tests/unit/test_rollup_catalog_snapshot.py`)
- Tests: `tests/unit/test_urban_heat_indicators.py` (rewritten on the legacy keys), `test_published_metrics.py:200-224`, `test_catalog_execution_contract.py:235,302` (pushdown counts), (`tests/unit/assets/test_asset_graph.py:236-239` counts stay 52/55: four own-pixel maps go, four inputs gain maps), `test_urban_heat_legacy.py:380` (`test_legacy_retires_reviewed_only_keys`: those keys are now Task 2's)

**Interfaces:**
- Consumes: `LEGACY_RESULT_KEYS` and the input keys (e.g. `lst_c`), both from `_heat_keys.py`; the indicators import nothing else of the loaders.
- Produces: ten input slugs = the cell's loader value, unscored, all with map publication; three sub-indices, `urban_heat_guhvi`, `urban_heat_guhvi_class` = the legacy observations; `pct_*` slugs unchanged.

- [ ] **Step 1: Failing tests** (through `test_urban_heat_indicators.py`'s existing kernel seam)

```python
def test_inputs_publish_the_loaders_cell_value(): ...      # lst_c 31.2 → urban_heat_land_surface_temp_c 31.2
def test_index_slugs_publish_legacy_results(): ...         # legacy_guhvi 0.41 → urban_heat_guhvi 0.41; class 4 → 4
def test_no_own_pixel_slugs():
    assert not [m for m in published_metrics() if m.slug.endswith("_cell")]
def test_indicators_import_only_heat_keys(): ...           # urban_heat indicators module imports no loader module but _heat_keys
def test_every_input_slug_has_a_map(): ...                 # the ten input slugs: publication is not None
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; regenerate the two baselines; confirm `reports/build.py:91-99` and `reports/view.py:350-355` slugs still publish.
- [ ] **Step 4: Run** `make lint type-check test-fast` → PASS.
- [ ] **Step 5: Commit** `feat(heat): slugs read the legacy loader; own-pixel slugs removed`.

### Task 4: Delete `reviewed` (§6.5)

**Files:**
- Modify: `loaders/builtins/_layer_roles.py:26` (`HeatMethod = Literal["legacy_open", "legacy_ee"]`; no default on `HotSeasonParams.method` `hot_season.py:115-116` and `UrbanHeatLoaderParams.method` `urban_heat.py:176`), `hot_season.py` (CHELSA season, `season`/`season_start_month`/`monthly_tasmax`/fetch-cache params `:91-112`, reviewed selector/source/runtime/derive, per-sensor helpers legacy does not call), `urban_heat.py` (reviewed returns and derive path `:428-692`, period check, `_LAND_SEEN_SHARE`, docstring), `_hot_season_legacy.py:4` (docstring names CHELSA), `imagery/lcz.py` (`clip`, `heat_rank`, `cell_rank`: only the reviewed path uses them), `imagery/modis.py` (receives `SEASON_MONTHS`, `hottest_start_month`), `apply_provisioning.py` (`HEAT_DATASETS["chelsa"]` `:89-95`; CHELSA in the `urban_heat` citation `:493-504`), `api/routes/assets.py:67,495-496` (`CLIMATE_SEASON`), `reports/build.py:108-117` (`_HEAT_CITATION`: MODIS, Landsat on USGS/Planetary Computer, Sentinel-2, RUB LCZ, WorldPop, GUHVI assets, Earth Engine), `reports/about.py:83-100` (read the legacy details: `scene_ids`, `method`, `inputs`), `indicators/_metric_labels.py:93-95` (basis: "legacy's grid: 1 km, 100 m under 25 km²"), `src/ghsci/i18n/messages/{en,es,es.review}.json` (`about_imagery_heat`), `src/ghsci/i18n/app/{es,es.review}.json:158` (`basis.per_km_square`, the new basis text), `reports/context.py:228-233` (`ReportImagery` docstring: no GRDI under `legacy_ee`), loader spec front matter `docs/architecture/specs/loaders/{landsat_hot_season,s2_hot_season,urban_heat}.md` (`season`, `season_start_month`, `monthly_tasmax` out)
- Delete: `imagery/chelsa.py`; reviewed-only tests `tests/unit/test_hot_season_layers.py`, `test_urban_heat_loader.py`, the CHELSA parts of `test_imagery_heat_inputs.py` (the `hottest_start_month` tests `:38-41` move to the modis tests), `test_hot_season_legacy_routes.py:35-46,117-122`, `test_imagery_value_pins.py:22-30`, `test_urban_heat_legacy.py:362-375` (`test_reviewed_retires_legacy_results`), `tests/contract/test_urban_heat_loader_contract.py:107`, `tests/_support/sentinel2.py` (`chelsa_months`, `run_heat`, `run_hot_season`), `tests/integration/test_urban_heat_live.py`, `test_urban_heat_40m_live.py`, CHELSA rows in `tests/unit/test_assets_reads.py`, tests of the deleted `lcz` helpers; `tests/unit/test_report_view.py:548-573` (heat imagery lines, updated); `tests/e2e/test_reference_project_layout_parity.py`'s `chelsa`/`lcz.clip` monkeypatches
- Port, not delete: `tests/unit/test_urban_heat_source_pins.py` (ages, `_grdi_source`, `_lcz_source` under `legacy_open`)
- Test: `tests/unit/test_heat_reviewed_removed.py` (new)

- [ ] **Step 1: Failing test**

```python
def test_reviewed_heat_is_gone():
    assert get_args(HeatMethod) == ("legacy_open", "legacy_ee")
    assert importlib.util.find_spec("ghsci.imagery.chelsa") is None
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Delete, move and port** as listed; `rg -n "reviewed" src/ghsci/loaders/builtins/{hot_season,urban_heat,_layer_roles}.py src/ghsci/imagery src/ghsci/reports` shows no heat use (green's `reviewed` stays).
- [ ] **Step 4: Run** `make lint type-check test-fast test-pre-merge`, `pytest tests/e2e/test_reference_project_layout_parity.py` → green.
- [ ] **Step 5: Commit** `refactor(heat): remove the reviewed method and CHELSA`.

### Task 5: Interface (§6.6)

**Files:**
- Modify: `api/routes/assets.py` (`_heat_reads` `:416-450` rewritten from the legacy details per method: `inputs` holds `earth_engine`/`worldpop_gp_100m`/`guhvi_coastlines`…, `heat_inputs.py:76-81,115-120`; Earth Engine credit per layer `:476-481`: `landsat_hot_season` under `legacy_ee` → `EARTH_ENGINE_LANDSAT`, `s2_hot_season` → `EARTH_ENGINE_SENTINEL2`, heat no longer through green's `EARTH_ENGINE_METHODS`; `heat_season` listed as a MODIS read), `apply_provisioning.py:61-68,89-95` (`EARTH_ENGINE_LANDSAT`; `HEAT_DATASETS` for MODIS, RUB LCZ, WorldPop GP 100 m, GUHVI SHDI/IMR/coastlines, OSM water), `loaders/pins.py:17-28` (as needed), `svelte/src/lib/workflow/vocabulary.ts` (`heat_season` in `STEPS` `:57-72`, `FETCHED_ROLES` `:84-90`, `LOADER_ORDER` before the composites `:94-109`, `LOADER_NOUNS` `:280-292`), `svelte/messages/{en,es,es.review}.json` (the step noun), run details: `not_checked_against_legacy` with its reason where run details render (as found); `storage/duckdb/source_catalog.py:64-73` (`register_or_get_source` refreshes an existing row's citation), `apply_provisioning.py:485-505` (one `urban_heat` row, citation of the configured method: `legacy_ee` names MODIS, Landsat and Sentinel-2 on Earth Engine, RUB LCZ, WorldPop GP 100 m, the GUHVI assets; `legacy_open` the open copies)
- Test: `tests/unit/storage/` (source-catalog refresh: same id, new citation), `tests/unit/test_assets_reads.py`, `tests/unit/assets/test_impact.py`, `tests/e2e/test_assets_endpoint.py`, the credits tests (as found beside `catalog/attribution.py`)

- [ ] **Step 1: Failing tests**

```python
def test_earth_engine_heat_is_credited_per_sensor():
    reads = asset_reads(heat_layers(method="legacy_ee"))
    assert reads["landsat_hot_season"] == EARTH_ENGINE_LANDSAT
    assert reads["s2_hot_season"] == EARTH_ENGINE_SENTINEL2

def test_open_heat_is_not_credited_to_earth_engine():
    reads = asset_reads(heat_layers(method="legacy_open"))
    assert EARTH_ENGINE_LANDSAT not in reads.values()

def test_heat_inputs_are_listed_under_each_method():
    for method in ("legacy_ee", "legacy_open"):
        names = {r.dataset for r in heat_reads(legacy_details(method))}
        assert {"MODIS", "LCZ", "WorldPop", "GUHVI", "water"} <= names   # names as registered

def test_credits_follow_the_current_method(pb):
    register_old_reviewed_urban_heat_row(pb)          # the CHELSA citation of today, same slot and version
    provision_apply(make_project_config(urban_heat={"method": "legacy_ee"}), pb)
    text = credits_text(read_credits(pb, data_generation=None))
    assert "CHELSA" not in text and "Earth Engine" in text and "MODIS" in text
```

(`heat_layers`, `legacy_details` = fixtures in `test_assets_reads.py`, built from real legacy details.)
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `make lint type-check test-fast`, `npm --prefix svelte run check` → PASS.
- [ ] **Step 5: Commit** `feat(heat): Data page and run details for the legacy methods`.

### Task 6: Release docs

**Files:**
- Modify: `docs/architecture/LOADER_CONFIGURATION.md` (heat section: method, year, default year), `CHANGELOG.md` Unreleased (heat runs legacy's method; `reviewed` removed; old heat values retired on the next run; drafts healed; every project's data phase shows "settings changed" once after deploy), `docs/DEPLOY.md:174-190,796-799` (Earth Engine credential needed for heat's default; USGS optional for `legacy_open`; GRDI copy), `docs/architecture/CACHING.md:262` (CHELSA `cache.dir/climate` row → MODIS `cache.dir/modis`), `docs/architecture/05_DATA_PIPELINE.md:180` (heat chain with `heat_season`)

- [ ] **Step 1: Edit.** **Step 2:** `make lint test-fast` → exit 0. **Step 3: Commit** `docs(heat): release notes and deploy`.

### Task 7: Slice check

- [ ] `make test-pre-merge` and `pytest tests/e2e` → green.
- [ ] `test_heat_layers_live.py -k legacy_open` on two cities through the production wiring (no Earth Engine without the owner's word) → every gate as in slice 4.
- [ ] Adversarial review of the slice (subagent); fix until no critical; ledger rulings.
