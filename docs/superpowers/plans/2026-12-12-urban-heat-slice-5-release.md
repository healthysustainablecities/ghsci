# Urban heat slice 5 — release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Production heat runs legacy's method: a method setting (`legacy_ee` default, `legacy_open`), `heat_season` required, `reviewed` deleted, slugs fed by the legacy loader, old values retired on a method change.

**Architecture:** The gate harness's wiring (`testing/legacy_runs.py:208-241`) moves into production provisioning and the resolver, and the harness then calls production's. Green's method field (`settings/green_space.py:28-43`, resolver `apply_resolution.py:753-783`) is the template. Everything only `reviewed` used is deleted, not flagged.

**Tech Stack:** Python 3.12, Pydantic, DuckDB, SvelteKit (schema-driven `ConfigForm`), pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` — §7 item 5, with §3 (upstream kind), §6.2, §6.4, §6.5, §6.6.

## Global Constraints

- Method values `legacy_ee` (default) and `legacy_open`; `reviewed` removed (spec §1, §8).
- `legacy_open` is in: its method checks passed (42 tests on legacy's inputs, slice 4; owner 2026-12-11: checked by method, not by pass values).
- No compatibility for existing projects (owner, 2026-12-09); breaking projects is OK.
- Slug names stay (§6.4).
- Credentials server-side only; never in params, details or pins.
- Gates per task: `PATH="$PWD/.venv/bin:$PATH" make lint type-check` and `make test-fast`.
- Stage named files only; never `docs/architecture/METHODOLOGY_DECISIONS.md`.
- One PR after slice 6, on the owner's word. Adversarial review after the slice.
- ADR 0025 and the method review are slice 6, not here.

## Decisions in this plan (my calls)

- **Reset without a reset.** Stored drafts lose the five removed keys through `settings/draft.py`'s obsolete-key healing; stored heat values from `reviewed` are retired by §6.2's check, since a `reviewed` run's details hold no `method` (missing counts as different). No `reset-data` needed. Cost if wrong: an old heat value survives until the next heat run fails — the test in Task 2 pins it.
- **Field labels stay English** in the form's schema, as green's are (`ConfigForm` reads `x-ui.enumNames`; no locale has per-field keys). Locale strings are added only where the app already keeps them (section text, Data page step noun).
- **`climate_cache_dir` becomes `download_cache_dir`** (the store's root) in the launcher, worker and resolver: CHELSA is gone; `heat_season` reads `root / "modis"`, `urban_heat` the root.
- **`chelsa.py` deleted**; `SEASON_MONTHS` and `hottest_start_month` move into `imagery/modis.py`, their only remaining user.

## Review Focus

1. Project with no `metric_crs` set — the default, most projects (`project_config.py:114`: unset means the local UTM zone): heat runs in the region's UTM zone, as `urban_heat.py:593` and `open_space.py:691` already do via `resolve_metric_crs` — Task 1 test.
2. Stored draft holding `season`/`scale_m`/… or `method: reviewed`: loads, heals to `legacy_ee` — Task 1 test.
3. Method A → B where B's `heat_season` fails: no heat value from A stays current — Task 2 test.
4. Data page under `legacy_ee`: Landsat credited to Landsat on Earth Engine, not Sentinel-2 (`assets.py:476-481` uses green's map today) — Task 5 test.
5. Indicator run on a project whose heat ran before this release (own-pixel and reviewed keys still stored): no own-pixel slug published, no crash — Task 3 test.

---

### Task 1: Method setting and production wiring

**Files:**
- Modify: `src/ghsci/settings/urban_heat.py`, `src/ghsci/settings/draft.py`, `src/ghsci/orchestration/resolver/apply_resolution.py`, `src/ghsci/orchestration/provisioning/apply_provisioning.py` (path as found), `src/ghsci/loaders/builtins/hot_season.py`, `src/ghsci/loaders/builtins/urban_heat.py`, `src/ghsci/loaders/builtins/heat_season.py`, `src/ghsci/testing/legacy_runs.py`
- Test: `tests/unit/test_urban_heat_resolution.py` (new, beside `test_green_space_resolution.py`), `tests/unit/test_settings_draft.py` (existing draft-healing tests, as found)

**Interfaces:**
- Produces: `UrbanHeatConfig.method: Literal["legacy_ee", "legacy_open"] = "legacy_ee"`, `UrbanHeatConfig.year` kept; fields `season`, `season_start_month`, `scale_m`, `normalisation`, `min_land_share` removed. Provisioning registers source `heat_season` (the harness's row: provider `derived`, storage `raster`, role `custom`, loader `heat_season`, MODIS citation). Resolver emits `heat_season` and passes `{"method", "metric_crs"}` to `heat_season`, both composites and `urban_heat`. `heat_season` is in `upstream_loaders` (required) of both composites and `urban_heat`.

- [ ] **Step 1: Failing tests**

```python
def test_heat_chain_runs_the_chosen_method():
    args = resolve(config(urban_heat={"method": "legacy_open"}, metric_crs="EPSG:32632"))
    assert [c.__name__ for c in args.loader_classes][-4:] == [
        "HeatSeasonLoader", "LandsatHotSeasonLoader", "S2HotSeasonLoader", "UrbanHeatLoader"]
    for role in ("heat_season", "landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert args.params_by_role[role]["method"] == "legacy_open"
        assert args.params_by_role[role]["metric_crs"] == "EPSG:32632"
    assert "heat_season" in args.sources

def test_default_method_is_earth_engine():
    assert UrbanHeatConfig().method == "legacy_ee"

def test_heat_runs_without_a_metric_crs():
    args = resolve(config(metric_crs=None))   # the default
    assert "UrbanHeatLoader" in [c.__name__ for c in args.loader_classes]
    assert args.params_by_role["heat_season"].get("metric_crs") is None

def test_unset_crs_is_the_regions_utm_zone():
    p = HeatSeasonLoaderParams(method="legacy_open", year=2024, region_wkt=TURIN_WKT)
    assert crs_of(p) == "EPSG:32632"          # heat_season, both composites, urban_heat alike

def test_heat_season_is_required_upstream():
    for loader in (LandsatHotSeasonLoader, S2HotSeasonLoader, UrbanHeatLoader):
        assert "heat_season" in loader.spec.upstream_loaders
        assert "heat_season" not in loader.spec.optional_upstream_loaders

def test_old_heat_draft_heals():
    draft = heal({"urban_heat": {"season": "fixed", "season_start_month": 6, "scale_m": 1000,
                                 "normalisation": "x", "min_land_share": 0.5, "method": "reviewed"}})
    assert draft["urban_heat"] == {}   # method falls back to the default
```

- [ ] **Step 2: Run** `pytest tests/unit/test_urban_heat_resolution.py tests/unit/test_settings_draft.py -q` → FAIL (no `method` field, no `heat_season` in the chain).
- [ ] **Step 3: Implement.** Settings field with `x-ui.enumNames` `{"legacy_ee": "Legacy method on Earth Engine", "legacy_open": "Legacy method on open data"}`, not `advanced`. Draft healing: add the five keys to `_OBSOLETE_URBAN_HEAT_KEYS` and drop `method` when it is not one of the two values. Resolver: copy the harness's wiring (`legacy_runs.py:208-241`) into the heat branch; `heat_season` gets `fetch_cache_dir = download_cache_dir / "modis"`; drop the `season`/`season_start_month`/`scale_m` params. Pass `metric_crs` only when the project sets one (as green does, `apply_resolution.py:721-722`). In `heat_season`, the legacy composites and the legacy `urban_heat` path, `metric_crs: str | None = None`, resolved once per loader with `resolve_metric_crs(region_4326, p.metric_crs)` (`roi/_geometry.py:806`): the same region gives the same zone in all four. Provisioning registers the `heat_season` source. Move `HEAT_SEASON` from `optional_upstream_loaders` to `upstream_loaders`; `heat_season` loader spec `required=True` only if the other heat layers are (match them). Harness: delete its own registration and param wiring; set `urban_heat.method` in the config instead.
- [ ] **Step 4: Run** the tests above, then `pytest tests/unit -q -k "heat or resolution or provisioning or draft"` → PASS.
- [ ] **Step 5: Commit** `feat(heat): method setting; heat_season required and wired in production`.

### Task 2: Retire heat on a method change (§6.2)

**Files:**
- Modify: `apply_provisioning.py` (`provision_apply`, beside the GTFS retire at `:525-536`)
- Test: `tests/unit/test_heat_method_change.py` (new)

**Interfaces:**
- Consumes: `observation.list_current_observations(attribute_key=..., feature_type_slug="grid_cell", limit=1)`, `ingestion_run.get(run_id).details_json`, `observation.retire_current_observations_of_key`, `feature.retire_current_features_of_type`, `urban_heat.OBSERVATION_KEYS`.
- Produces: `_retire_heat_of_other_method(pb, method: str) -> bool` in `apply_provisioning.py`, called from `provision_apply` when heat is in the chain.

- [ ] **Step 1: Failing tests**

```python
def test_a_b_a_a_retires_on_each_change_only(pb):
    write_heat(pb, method="legacy_ee")
    assert _retire_heat_of_other_method(pb, "legacy_open") is True
    assert no_current_heat(pb) and no_current_composites(pb)
    write_heat(pb, method="legacy_open")
    assert _retire_heat_of_other_method(pb, "legacy_ee") is True
    write_heat(pb, method="legacy_ee")
    assert _retire_heat_of_other_method(pb, "legacy_ee") is False
    assert current_heat(pb)

def test_values_from_before_the_release_are_retired(pb):
    write_heat(pb, method=None)           # a reviewed run: no "method" in details
    assert _retire_heat_of_other_method(pb, "legacy_ee") is True

def test_no_heat_retires_nothing(pb):
    assert _retire_heat_of_other_method(pb, "legacy_ee") is False
```

- [ ] **Step 2: Run** → FAIL (name not defined).
- [ ] **Step 3: Implement** as §6.2: first current observation of any `OBSERVATION_KEYS` key → its run → `details_json.get("method")`; differs (missing included) → retire every key and the current `landsat_hot_season`/`s2_hot_season` features.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(heat): retire the other method's heat on a method change`.

### Task 3: What heat publishes (§6.4)

**Files:**
- Modify: `src/ghsci/indicators/builtins/urban_heat.py`, `indicators/builtins/_params.py`, `indicators/config.py`, `indicators/metrics.py`, `indicators/builtins/_rollups.py`, `loaders/builtins/_heat_keys.py`, `loaders/builtins/_urban_heat_legacy.py` (stop writing own-pixel keys; drop the "at the release" comment)
- Regenerate: `tests/fixtures/indicators/published_metrics.json`, `tests/unit/rollup_catalog_baseline.json` (`python tests/unit/test_rollup_catalog_snapshot.py`)
- Test: `tests/unit/test_urban_heat_indicators.py` (rewritten for the legacy keys)

**Interfaces:**
- Consumes: `LEGACY_RESULT_KEYS` (`hei`, `hsi`, `aci`, `guhvi`, `guhvi_class` → `legacy_*` observation keys); the ten input observation keys the legacy loader writes on cells.
- Produces: ten input slugs = the cell's loader value, unscored, all with map publication; sub-index, `urban_heat_guhvi`, `urban_heat_guhvi_class` = the legacy observations; the two `pct_*` slugs unchanged. Own-pixel slugs, `OWN_PIXELS`, `_on_own_pixels`, `HEAT_INPUTS` scoring, `HeatIndexParams` and its seeds deleted.

- [ ] **Step 1: Failing tests**

```python
def test_inputs_publish_the_loaders_cell_value():
    out = run_kernels(cells={"c1": {"lst": 31.2, "legacy_guhvi": 0.41, "legacy_guhvi_class": 4}})
    assert out["urban_heat_land_surface_temp_c"]["c1"] == 31.2
    assert out["urban_heat_guhvi"]["c1"] == 0.41
    assert out["urban_heat_guhvi_class"]["c1"] == 4

def test_no_own_pixel_slugs():
    assert not [m.slug for m in published_metrics() if m.slug.endswith("_cell")]

def test_every_input_slug_has_a_map():
    assert all(spec.publication is not None for spec in HEAT_INPUT_SLUGS)

def test_old_stored_keys_do_not_break_a_run():
    out = run_kernels(cells={"c1": {"lst": 30.0, "lst_cell": 29.0, "legacy_guhvi": 0.2,
                                    "legacy_guhvi_class": 2}})
    assert "urban_heat_land_surface_temp_c_cell" not in out
```

(`run_kernels`/`HEAT_INPUT_SLUGS` = the module's existing test seam and slug table, as found.)
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; regenerate the two baselines; check `reports/build.py:91-99` and `reports/view.py:350-355` slugs still exist.
- [ ] **Step 4: Run** `pytest tests/unit -q -k "heat or published_metrics or rollup"` → PASS.
- [ ] **Step 5: Commit** `feat(heat): slugs read the legacy loader; own-pixel slugs removed`.

### Task 4: Delete `reviewed` (§6.5)

**Files:**
- Modify: `loaders/builtins/_layer_roles.py` (`HeatMethod = Literal["legacy_open", "legacy_ee"]`), `hot_season.py` (CHELSA season, reviewed selector/source/runtime/derive, per-sensor reviewed helpers legacy does not call), `urban_heat.py` (reviewed returns and derive path, period check, `_LAND_SEEN_SHARE`, module docstring), `imagery/modis.py` (receives `SEASON_MONTHS`, `hottest_start_month`), `apply_provisioning.py` (`HEAT_DATASETS["chelsa"]`, CHELSA in the `urban_heat` citation), `api/routes/assets.py` (`CLIMATE_SEASON`), `launch/run_launcher.py`, `workflow/phase_thunks.py`, `orchestration/worker.py` (`climate_cache_dir` → `download_cache_dir`), `reports/build.py` (`_HEAT_CITATION`: MODIS, USGS/Planetary Computer Landsat, Sentinel-2, GUHVI assets, Earth Engine), `reports/about.py` (read `scene_ids` and `method` from the legacy details), `indicators/_metric_labels.py:93-95` (basis: "legacy's 1 km grid"), `src/ghsci/i18n/messages/{en,es,es.review}.json` `about_imagery_heat`
- Delete: `imagery/chelsa.py`; reviewed-only tests `tests/unit/test_hot_season_layers.py`, `test_urban_heat_loader.py`, `test_urban_heat_source_pins.py`, `tests/integration/test_urban_heat_reapply.py`, `test_urban_heat_live.py`, `test_urban_heat_40m_live.py`, CHELSA parts of `test_imagery_heat_inputs.py`, `tests/unit/assets/test_impact.py:236-256`, CHELSA rows in `tests/unit/test_assets_reads.py`; keep any test whose subject legacy still uses (check each import first)
- Test: `tests/unit/test_heat_reviewed_removed.py` (new)

- [ ] **Step 1: Failing test**

```python
def test_reviewed_is_gone():
    assert get_args(HeatMethod) == ("legacy_open", "legacy_ee")
    assert importlib.util.find_spec("ghsci.imagery.chelsa") is None
    src = pathlib.Path("src/ghsci")
    hits = [p for p in src.rglob("*.py") if re.search(r"chelsa|CHELSA", p.read_text())]
    assert hits == []
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Delete and move** as listed; `rg -n "reviewed" src/ghsci/loaders src/ghsci/imagery src/ghsci/reports` then shows heat nothing (green's `reviewed` stays).
- [ ] **Step 4: Run** the test, then `make test-fast` → PASS.
- [ ] **Step 5: Commit** `refactor(heat): remove the reviewed method and CHELSA`.

### Task 5: Interface (§6.6)

**Files:**
- Modify: `api/routes/assets.py` (heat-aware Earth Engine credit: `landsat_hot_season` under `legacy_ee` → Landsat on Earth Engine, `s2_hot_season` → Sentinel-2 on Earth Engine; `heat_season` listed as a MODIS read), `apply_provisioning.py:61-68` (the Landsat Earth Engine dataset name, beside `EARTH_ENGINE_SENTINEL2`), `loaders/pins.py`, `svelte/src/lib/workflow/vocabulary.ts` (`heat_season` in `STEPS`, `FETCHED_ROLES`, `LOADER_ORDER` before the composites, `LOADER_NOUNS`), `svelte/messages/{en,es,es.review}.json` (the noun), run details: show `not_checked_against_legacy` with its reason where run details render (as found), `svelte/tests/e2e/deterministic/settings-forms.spec.ts:23-43`
- Regenerate: schema baseline (command in `tests/unit/config/test_schema_baseline_parity.py:30-33`), `make generate-api` (`openapi.json`, `schema.d.ts`)
- Test: `tests/unit/test_assets_reads.py`, `tests/unit/assets/test_impact.py`, the e2e spec

- [ ] **Step 1: Failing tests**

```python
def test_heat_composites_are_credited_to_their_own_sensor_on_earth_engine():
    reads = asset_reads(layers(method="legacy_ee"))
    assert reads["landsat_hot_season"] == EARTH_ENGINE_LANDSAT
    assert reads["s2_hot_season"] == EARTH_ENGINE_SENTINEL2
    assert "heat_season" in reads

def test_open_heat_is_not_credited_to_earth_engine():
    reads = asset_reads(layers(method="legacy_open"))
    assert reads["landsat_hot_season"] != EARTH_ENGINE_LANDSAT
```

e2e: the heat form shows the method select with the two labels; draft saved is `{"method": "legacy_open"}`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**, regenerate the three generated files.
- [ ] **Step 4: Run** unit tests, `npm --prefix svelte run check`, the e2e spec → PASS.
- [ ] **Step 5: Commit** `feat(heat): method in the interface; Earth Engine credit per sensor`.

### Task 6: Release docs

**Files:**
- Modify: `docs/architecture/specs/loaders/{heat_season,landsat_hot_season,s2_hot_season,urban_heat}.md` (required upstream, method param, no reviewed), `docs/architecture/LOADER_CONFIGURATION.md` (heat section: method, year), `CHANGELOG.md` Unreleased (heat runs legacy's method; `reviewed` removed; old heat values retired on the next run; drafts healed), `docs/DEPLOY.md:174-190` (Earth Engine credential needed for heat's default; USGS optional for `legacy_open`; GRDI copy)
- Test: `tests/unit/test_loader_spec_parity.py`

- [ ] **Step 1: Run** `pytest tests/unit/test_loader_spec_parity.py -q` → FAIL after Tasks 1-4 (specs out of sync), or PASS if the earlier tasks updated them.
- [ ] **Step 2: Edit** the docs.
- [ ] **Step 3: Run** → PASS; `make lint type-check test-fast` → exit 0.
- [ ] **Step 4: Commit** `docs(heat): release notes, deploy and loader specs`.

### Task 7: Slice check

- [ ] Rerun `test_heat_layers_live.py` `legacy_open` on two cities through the production wiring (no Earth Engine without the owner's word) → every gate as in slice 4.
- [ ] Adversarial review of the slice (subagent); fix until no critical; ledger rulings.
