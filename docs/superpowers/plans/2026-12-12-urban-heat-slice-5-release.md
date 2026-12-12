# Urban heat slice 5 — release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Production heat runs legacy's method: a method setting (`legacy_ee` default, `legacy_open`), `heat_season` an upstream of every heat loader, `reviewed` deleted, slugs fed by the legacy loader, the other method's heat retired on a method change.

**Architecture:** The gate harness's wiring (`testing/legacy_runs.py:208-241`) moves into production provisioning and the resolver; the harness then sets `urban_heat.method`/`year` in the config and calls production's. Green's method field (`settings/green_space.py:17-43`, resolver `apply_resolution.py:753-783`, Spanish strings `i18n/app/es.json`) is the template. `heat_season` decides the season's year and the metric CRS once, writes both on its sentinel beside `window` and `scale_m`, and every heat loader reads them from there (`_legacy_study.season_params`). Everything only `reviewed` used is deleted.

**Tech Stack:** Python 3.12, Pydantic, DuckDB, SvelteKit (schema-driven `ConfigForm`), pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` — §7 item 5, with §3 (upstream kind), §5 (default year), §6.2, §6.4, §6.5, §6.6.

## Global Constraints

- Method values `legacy_ee` (default) and `legacy_open`; heat's `reviewed` removed (spec §1, §8). Green's `reviewed` untouched.
- `legacy_open` is in: its method checks passed (42 tests on legacy's inputs, slice 4; owner 2026-12-11: checked by method, not by pass values).
- No compatibility for existing projects (owner, 2026-12-09); breaking projects is OK.
- Slug names stay (§6.4).
- Every heat loader stays `required=False`: a failed `heat_season` skips its dependants and the run ends partial, other layers and indicators go on (`orchestrator.py:20-30, 580-590`; ADR 0022 decision 5). Never `required=True` (fails the whole run).
- Credentials server-side only; never in params, details or pins.
- Every task ends green on `PATH="$PWD/.venv/bin:$PATH" make lint type-check` and `make test-fast`; Tasks 1 and 7 also on `make test-pre-merge`.
- Stage named files only; never `docs/architecture/METHODOLOGY_DECISIONS.md`.
- Earth Engine live tests only on the owner's word.
- One PR after slice 6, on the owner's word. Adversarial review after the slice. ADR 0025 and the method review are slice 6.

## Decisions in this plan (my calls)

- **Reset without a reset.** Stored drafts lose the five removed keys through `settings.draft.normalize_draft`'s obsolete-key healing (`_OBSOLETE_URBAN_HEAT_KEYS`, `draft.py:49`). No draft can hold `urban_heat.method` today (the field never existed, `extra="forbid"`), so `method` is not healed. Stored heat values from `reviewed` are retired by §6.2's check: a reviewed run's details hold no `method` (`urban_heat.py:582-587`; the runner adds only `loader_code_version`, `runner.py:520-524`), and missing counts as different.
- **Unset `metric_crs` (the default) = the region's UTM zone**, resolved once in `heat_season` with `resolve_metric_crs(region_4326, p.metric_crs)` (`roi/_geometry.py:806`), as `open_space.py:691` and `urban_heat.py:593` do.
- **Unset year = the last whose season has ended** (spec §5; today's setting promises it, `settings/urban_heat.py:28`). The resolver passes `year` only when the user set it, plus `default_year = target_year`; `heat_season` tries `default_year`, then `default_year - 1` when that season has not ended; a year the user set is never moved (refused as today).
- **Method field is `advanced: True`**, like green's. The heat form then shows only `year` outside Advanced. Owner may overrule.
- **`climate_cache_dir` becomes `download_cache_dir`** (the store's root, which it already is the parent of): CHELSA is gone; `heat_season` reads `root / "modis"`, `urban_heat` the root.
- **`chelsa.py` deleted**; `SEASON_MONTHS` and `hottest_start_month` move into `imagery/modis.py`, their only remaining user.

## Review Focus

1. Project with no `metric_crs` (the default): heat runs in the region's UTM zone; all four heat loaders use the same zone — Task 1 tests.
2. Project whose target year is the current year, season not ended (default `target_year: 2026`, `svelte/.../defaults.ts:164`; southern seasons crossing December): heat runs on the previous season — Task 1 test.
3. Method A → B where B's `heat_season` fails: no heat value from A stays current; run partial, other layers and indicators done — Task 2 tests.
4. Deployment with no Earth Engine credential under the default `legacy_ee`: heat skipped (`EarthEngineUnavailable`, `earth_engine_client.py:48-89`), run partial, rest succeeds — Task 2 test.
5. Data page under `legacy_ee`: Landsat credited to Landsat on Earth Engine, the GUHVI assets, LCZ, WorldPop, water and MODIS listed — Task 5 tests.

---

### Task 1: Method setting, production wiring, season year and CRS

**Files:**
- Modify: `src/ghsci/settings/urban_heat.py`, `settings/draft.py:49`, `orchestration/resolver/apply_resolution.py` (heat branch `:803-861`; `_SETTINGS_ONLY_IDS` `:185-201` gains `heat_season`), `orchestration/.../apply_provisioning.py` (register the `heat_season` source), `indicators/config.py:116-117` (drop the two seeds), `loaders/builtins/heat_season.py` (`metric_crs: str | None = None`, `year: int | None`, `default_year: int | None`; sentinel attributes gain `metric_crs`, `year`), `loaders/builtins/_legacy_study.py:38-50` (`season_params` returns `metric_crs` and `year` from the season; the `metric_crs is None` refusal goes), `loaders/builtins/_layer_roles.py` (`crs_of`, `year_of` beside `window_of`), `hot_season.py`/`urban_heat.py` (`HEAT_SEASON` moves from `optional_upstream_loaders` to `upstream_loaders`; legacy paths take CRS and year from `season_params`), `launch/run_launcher.py`, `workflow/phase_thunks.py:663`, `orchestration/worker.py:146` (`climate_cache_dir` → `download_cache_dir`), `testing/legacy_runs.py:200-241` (own registration and wiring deleted; config sets `urban_heat.method`, `urban_heat.year`), `src/ghsci/i18n/app/{es,es.review}.json:212-238` (the five fields' `schema.UrbanHeatConfig.*` keys out; `method.title`, `method.description`, `method.option.legacy_ee`, `method.option.legacy_open` in), `docs/architecture/specs/loaders/{heat_season,landsat_hot_season,s2_hot_season,urban_heat}.md` (spec §6.6: in the PR that changes each)
- Regenerate: schema baseline (command in `tests/unit/config/test_schema_baseline_parity.py:30-33`), `make generate-api`
- Fix or delete the tests this task breaks: `test_hot_season_layers.py:420`, `tests/unit/assets/test_impact.py:236-256`, `test_urban_heat_indicators.py:209`, `test_urban_heat_loader.py:851-931`, `test_hot_season_legacy_routes.py:102-106` (now: unset CRS runs), `test_worker_ipc.py:320`, `test_resolver_uses_raster_grid_chain.py:178,1532-1542`, `test_gtfs_coverage_basis.py:100`, `test_custom_areas_add_up.py:394-400` (online set gains `heat_season`), `tests/e2e/test_reference_project_layout_parity.py:71,131` (stub `heat_ee` as green's Earth Engine is stubbed), `svelte/tests/e2e/deterministic/settings-forms.spec.ts:23-43`
- Test: `tests/unit/test_urban_heat_resolution.py` (new, beside `test_green_space_resolution.py`), `tests/unit/config/test_draft_*` (as found), `tests/unit/test_heat_season_loader.py` (as found)

**Interfaces:**
- Produces: `UrbanHeatConfig.method: Literal["legacy_ee", "legacy_open"] = "legacy_ee"` with `x-ui: {"advanced": True, "enumNames": ["Legacy method on Earth Engine", "Legacy method on open data"]}` (a list in `enum` order: `api/vocabulary.py:126-132` zips them strictly); `year` kept; `season`, `season_start_month`, `scale_m`, `normalisation`, `min_land_share` removed. `_layer_roles.crs_of(result) -> str`, `year_of(result) -> int`. `season_params(...) -> {"window", "legacy_scale_m", "metric_crs", "year"}`.

- [ ] **Step 1: Failing tests**

```python
def test_heat_chain_runs_the_chosen_method():
    args = resolve(config(urban_heat={"method": "legacy_open"}))
    names = [c.__name__ for c in args.loader_classes]
    assert names[-4:] == ["HeatSeasonLoader", "LandsatHotSeasonLoader",
                          "S2HotSeasonLoader", "UrbanHeatLoader"]
    for role in ("heat_season", "landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert args.params_by_role[role]["method"] == "legacy_open"
    assert "heat_season" in args.sources

def test_default_method_is_earth_engine():
    assert UrbanHeatConfig().method == "legacy_ee"

def test_unset_crs_and_year_are_not_passed():
    args = resolve(config(metric_crs=None, target_year=2026))
    p = args.params_by_role["heat_season"]
    assert "metric_crs" not in p and "year" not in p and p["default_year"] == 2026

def test_set_crs_and_year_are_passed():
    args = resolve(config(metric_crs="EPSG:5635", urban_heat={"year": 2024}))
    assert args.params_by_role["heat_season"]["metric_crs"] == "EPSG:5635"
    assert args.params_by_role["heat_season"]["year"] == 2024

def test_settings_identities_know_heat_season():
    assert loader_settings_identities(config())   # no KeyError for heat_season

def test_heat_season_is_an_upstream_of_every_heat_loader():
    for loader in (LandsatHotSeasonLoader, S2HotSeasonLoader, UrbanHeatLoader):
        assert "heat_season" in loader.spec.upstream_loaders
        assert loader.spec.required is False

def test_unset_crs_is_the_regions_utm_zone():      # stubbed MODIS months
    season = run_heat_season(region=TURIN, metric_crs=None, year=2024)
    assert crs_of(season) == "EPSG:32632"

def test_default_year_steps_back_while_its_season_runs():
    season = run_heat_season(region=TURIN, default_year=2026, today=date(2026, 7, 1))
    assert year_of(season) == 2025

def test_a_set_year_never_moves():
    with pytest.raises(ValueError, match="has not ended"):
        run_heat_season(region=TURIN, year=2026, today=date(2026, 7, 1))

def test_composites_and_index_read_crs_and_year_from_the_season():
    assert season_params(upstreams_with(season(crs="EPSG:32632", year=2025)), ...)[
        "metric_crs"] == "EPSG:32632"

def test_old_heat_draft_heals():
    draft = normalize_draft({"urban_heat": {"season": "fixed", "season_start_month": 6,
        "scale_m": 1000, "normalisation": "x", "min_land_share": 0.5, "year": 2024}})
    assert draft["urban_heat"] == {"year": 2024}
```

(`run_heat_season` = the module's stubbed-MODIS seam in `tests/unit/test_heat_season_loader.py`, as found; `resolve`/`config` = the helpers of `test_green_space_resolution.py`.)
- [ ] **Step 2: Run** `pytest tests/unit/test_urban_heat_resolution.py tests/unit/test_heat_season_loader.py tests/unit/config -q` → FAIL.
- [ ] **Step 3: Implement** as in Files and Interfaces. `heat_season` resolves `year` from `p.year` or `default_year` (stepping back one only for `default_year`), and its selector and pin hold the resolved year and CRS, so a pin from an earlier default year stays valid until "Check for source updates".
- [ ] **Step 4: Run** the tests, regenerate the baseline and API files, then `make lint type-check test-fast test-pre-merge` → exit 0; `npm --prefix svelte run check` and the settings e2e spec → PASS.
- [ ] **Step 5: Commit** `feat(heat): method setting; heat_season wired in production; season year and CRS from the season`.

### Task 2: Retire heat on a method change; tiers (§6.2)

**Files:**
- Modify: `apply_provisioning.py` (`provision_apply` `:234`, beside the GTFS retire `:525-536`)
- Test: `tests/unit/test_heat_method_change.py` (new), `tests/integration/test_heat_tiers.py` (new, orchestrator with stubbed loaders as in `orchestrator`'s existing tier tests, as found)

**Interfaces:**
- Consumes: `observation.list_current_observations(attribute_key=..., feature_type_slug="grid_cell", limit=1)`, `ingestion_run.get(run_id).details_json`, `observation.retire_current_observations_of_key`, `feature.retire_current_features_of_type`, `urban_heat.OBSERVATION_KEYS`.
- Produces: `_retire_heat_of_other_method(pb, method: str) -> bool`, called from `provision_apply` when heat is in the chain. `RETIRED_HEAT_KEYS = ("lst_c_cell", "albedo_cell", "ndvi_hot_cell", "ndbi_cell")` (the four own-pixel keys, exact names from `urban_heat.py:122-127`), retired with the rest.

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

def test_no_heat_retires_nothing(pb):
    assert _retire_heat_of_other_method(pb, "legacy_ee") is False

def test_failed_season_skips_heat_only(orchestrated):
    run = orchestrated(fail={"heat_season"})
    assert run.status == "partial_success"
    assert run.skipped >= {"landsat_hot_season", "s2_hot_season", "urban_heat"}
    assert run.succeeded >= {"region", "raster_grid", "greenness"} and run.indicators_ran

def test_no_earth_engine_credential_skips_heat_only(orchestrated):
    run = orchestrated(raise_in={"heat_season": EarthEngineUnavailable("no credential")})
    assert run.status == "partial_success" and run.indicators_ran
```

(`HEAT_FEATURE_TYPES = ("heat_season", "landsat_hot_season", "s2_hot_season")`.)
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** as §6.2: first current observation of any `OBSERVATION_KEYS` key → its run → `details_json.get("method")`; differs (missing included) → retire every `OBSERVATION_KEYS` and `RETIRED_HEAT_KEYS` key and the current features of `HEAT_FEATURE_TYPES`.
- [ ] **Step 4: Run** → PASS; `make test-fast` → PASS.
- [ ] **Step 5: Commit** `feat(heat): retire the other method's heat on a method change`.

### Task 3: What heat publishes (§6.4)

**Files:**
- Modify: `indicators/builtins/urban_heat.py` (input kernels read the cell observation raw; sub-index/GUHVI/class kernels read `LEGACY_RESULT_KEYS`; `own_pixels`, `:408` `publication=None`, the own-pixel builder `:419-437` and its registration `:482-484`, `HEAT_INPUTS` scoring removed), `indicators/builtins/_params.py:155-165` (`HeatIndexParams` out), `indicators/metrics.py:46,120-137` (`_on_own_pixels` out), `indicators/builtins/_rollups.py:407-456` (only if it reads removed names), `loaders/builtins/_heat_keys.py:11` (`OWN_PIXELS` out), `loaders/builtins/urban_heat.py:122-127` (`_own` keys out of `_CELL_KEYS`; Task 2's `RETIRED_HEAT_KEYS` now retires them), `_urban_heat_legacy.py:45-46` comment
- Regenerate: `tests/fixtures/indicators/published_metrics.json` (dump `[m.model_dump(mode="json") for m in published_metrics()]`), `tests/unit/rollup_catalog_baseline.json` (`python tests/unit/test_rollup_catalog_snapshot.py`)
- Test: `tests/unit/test_urban_heat_indicators.py` (rewritten on the legacy keys), `test_published_metrics.py:200-224`, `test_urban_heat_legacy.py:380` (`test_legacy_retires_reviewed_only_keys`: keys move to Task 2)

**Interfaces:**
- Consumes: `LEGACY_RESULT_KEYS` (`_urban_heat_legacy.py:47-53`); input keys on cells = `INPUT_COLUMNS` (`_urban_heat_legacy.py:60-73`), e.g. `lst_c`.
- Produces: ten input slugs = the cell's loader value, unscored, all with map publication; three sub-indices, `urban_heat_guhvi`, `urban_heat_guhvi_class` = the legacy observations; `pct_*` slugs unchanged.

- [ ] **Step 1: Failing tests** (through the module's existing kernel seam, as found)

```python
def test_inputs_publish_the_loaders_cell_value(): ...      # lst_c 31.2 → urban_heat_land_surface_temp_c 31.2
def test_index_slugs_publish_legacy_results(): ...         # legacy_guhvi 0.41 → urban_heat_guhvi 0.41; class 4 → 4
def test_no_own_pixel_slugs():
    assert not [m for m in published_metrics() if m.slug.endswith("_cell")]
def test_every_input_slug_has_a_map():
    assert all(m.publication is not None for m in published_metrics() if m.slug in HEAT_INPUT_SLUGS)
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; regenerate the two baselines; confirm `reports/build.py:91-99` and `reports/view.py:350-355` slugs still publish.
- [ ] **Step 4: Run** `make lint type-check test-fast` → PASS.
- [ ] **Step 5: Commit** `feat(heat): slugs read the legacy loader; own-pixel slugs removed`.

### Task 4: Delete `reviewed` (§6.5)

**Files:**
- Modify: `loaders/builtins/_layer_roles.py:26` (`HeatMethod = Literal["legacy_open", "legacy_ee"]`; no defaults on `HotSeasonParams.method` `hot_season.py:115-116` and `UrbanHeatLoaderParams.method` `urban_heat.py:176`), `hot_season.py` (CHELSA season, reviewed selector/source/runtime/derive and per-sensor helpers legacy does not call), `urban_heat.py` (reviewed returns and derive path `:428-692`, period check, `_LAND_SEEN_SHARE`, docstring), `imagery/lcz.py` (`clip`, `heat_rank`, `cell_rank`: only the reviewed path uses them), `imagery/modis.py` (receives `SEASON_MONTHS`, `hottest_start_month`), `apply_provisioning.py` (`HEAT_DATASETS["chelsa"]` `:89-95`; CHELSA in the `urban_heat` citation `:493-504`), `api/routes/assets.py:67,495-496` (`CLIMATE_SEASON`), `reports/build.py:108-117` (`_HEAT_CITATION`: MODIS, Landsat on USGS/Planetary Computer, Sentinel-2, RUB LCZ, WorldPop, GUHVI assets, Earth Engine), `reports/about.py:83-100` (read the legacy details: `scene_ids`, `method`, `inputs`), `indicators/_metric_labels.py:93-95` (basis: "legacy's grid: 1 km, 100 m under 25 km²"), `src/ghsci/i18n/messages/{en,es,es.review}.json` (`about_imagery_heat`)
- Delete: `imagery/chelsa.py`; reviewed-only tests: `tests/unit/test_hot_season_layers.py`, `test_urban_heat_loader.py`, `test_imagery_heat_inputs.py` (CHELSA parts), `test_hot_season_legacy_routes.py:35-46,117-122`, `test_imagery_value_pins.py:22-30`, `test_urban_heat_legacy.py:362-375` (`test_reviewed_retires_legacy_results`), `tests/contract/test_urban_heat_loader_contract.py:107`, `tests/_support/sentinel2.py` (`chelsa_months`, `run_heat`, `run_hot_season`), `tests/integration/test_urban_heat_live.py`, `test_urban_heat_40m_live.py`, CHELSA rows in `tests/unit/test_assets_reads.py`, tests of the deleted `lcz` helpers
- Port, not delete: `tests/unit/test_urban_heat_source_pins.py` (ages, `_grdi_source`, `_lcz_source` under `legacy_open`), `tests/integration/test_urban_heat_reapply.py` (no-op reapply and outage under `legacy_open`)
- Test: `tests/unit/test_heat_reviewed_removed.py` (new)

- [ ] **Step 1: Failing test**

```python
def test_reviewed_heat_is_gone():
    assert get_args(HeatMethod) == ("legacy_open", "legacy_ee")
    assert importlib.util.find_spec("ghsci.imagery.chelsa") is None
    hits = [p for p in Path("src/ghsci").rglob("*.py")
            if re.search(r"chelsa|CHELSA", p.read_text())]
    assert hits == []
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Delete, move and port** as listed; `rg -n "reviewed" src/ghsci/loaders/builtins/{hot_season,urban_heat,_layer_roles}.py src/ghsci/imagery src/ghsci/reports` shows no heat use (green's `reviewed` stays).
- [ ] **Step 4: Run** `make lint type-check test-fast` → PASS.
- [ ] **Step 5: Commit** `refactor(heat): remove the reviewed method and CHELSA`.

### Task 5: Interface (§6.6)

**Files:**
- Modify: `api/routes/assets.py` (`_heat_reads` `:416-450` rewritten from the legacy details per method: `inputs` holds `earth_engine`/`worldpop_gp_100m`/`guhvi_coastlines`…, `heat_inputs.py:76-81,115-120`; Earth Engine credit per layer `:476-481`: `landsat_hot_season` under `legacy_ee` → `EARTH_ENGINE_LANDSAT`, `s2_hot_season` → `EARTH_ENGINE_SENTINEL2`, heat no longer through green's `EARTH_ENGINE_METHODS`; `heat_season` listed as a MODIS read), `apply_provisioning.py:61-68,89-95` (`EARTH_ENGINE_LANDSAT` and `HEAT_DATASETS` for MODIS, RUB LCZ, WorldPop GP 100 m, GUHVI SHDI/IMR/coastlines, OSM water), `loaders/pins.py:17-28` (as needed), `svelte/src/lib/workflow/vocabulary.ts` (`heat_season` in `STEPS` `:57-72`, `FETCHED_ROLES` `:84-90`, `LOADER_ORDER` before the composites `:94-109`, `LOADER_NOUNS` `:280-292`), `svelte/messages/{en,es,es.review}.json` (the step noun), run details: `not_checked_against_legacy` with its reason where run details render (as found)
- Test: `tests/unit/test_assets_reads.py`, `tests/unit/assets/test_impact.py`, `tests/e2e/test_assets_endpoint.py`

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
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `make lint type-check test-fast`, `npm --prefix svelte run check` → PASS.
- [ ] **Step 5: Commit** `feat(heat): Data page and run details for the legacy methods`.

### Task 6: Release docs

**Files:**
- Modify: `docs/architecture/LOADER_CONFIGURATION.md` (heat section: method, year, default year), `CHANGELOG.md` Unreleased (heat runs legacy's method; `reviewed` removed; old heat values retired on the next run; drafts healed; every project's data phase shows "settings changed" once after deploy, as heat's params change), `docs/DEPLOY.md:174-190,796-799` (Earth Engine credential needed for heat's default; USGS optional for `legacy_open`; GRDI copy)

- [ ] **Step 1: Edit.** **Step 2:** `make lint test-fast` → exit 0. **Step 3: Commit** `docs(heat): release notes and deploy`.

### Task 7: Slice check

- [ ] `make test-pre-merge` → green.
- [ ] `test_heat_layers_live.py -k legacy_open` on two cities through the production wiring (no Earth Engine without the owner's word) → every gate as in slice 4.
- [ ] Adversarial review of the slice (subagent); fix until no critical; ledger rulings.
