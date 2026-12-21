# Urban-heat inputs as map layers — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The ten GUHVI inputs leave the indicator catalog and become map layers. City and per-area population-weighted LST stay as indicators, with identical values.

**Architecture:** `LAYER_REGISTRY` is re-keyed by layer id. Each entry carries an explicit `feature_type` and a `unit_label`, so one feature type (`grid_cell`, a composite) can back several layers. Data URLs stay keyed by feature type; identity (manifest entry, raster key, UI state, i18n) moves to the id. The grid LST step becomes a `result_storage="intermediate"` indicator with no publication: its region rollup and custom-area twin are unchanged, and the publication moves onto the region rollup.

**Tech Stack:** Python 3.12 / FastAPI / Pydantic / DuckDB, SvelteKit 2 + Svelte 5 SPA, pytest, vitest.

**Spec:** `docs/superpowers/specs/2026-12-20-heat-inputs-as-layers-design.md`. Read it before any task.

## Global Constraints

- Start from `origin/main` (the display branch merged as #1037, 5a4c4e48a). Create branch `feat/heat-inputs-as-layers`. Cherry-pick the spec and plan commits (`1485fd616..claude/relaxed-volhard-993dc7`).
- Breaking existing projects is fine. No compat shims, no migration, no alias for the old layer keys (`grid_cell`, `landsat_hot_season`, `s2_hot_season` as ids).
- Grid attribute keys come from `_heat_keys.INPUT_COLUMNS[...][0]`. Never re-spell them.
- Unit labels and names are the deleted indicators' `MetricLabel.unit_label` / `.label` strings (`urban_heat.py`, `HEAT_INPUTS`). Copy them before deleting.
- Overview rule: `block_rule()` from `storage/interfaces/feature.py`. No new `value_rule` field.
- `manifest_schema_version` is not bumped (it digests the registry, which changes anyway).
- While working, run only touched tests through the project `.venv` (`uv run pytest …`). Before the PR, run once: `make test-fast`, then `cd svelte && npm run check && npm test`.
- Stage files by path, never `git add -A`. Open the PR only on the owner's word.
- Heat layers: `theme="urban_heat"`, `surface=True`, `default_visible=False`, `scenario_aware=False`, unique `z_index` below every vector layer (vector layers start at 20; region is 10).

## Review Focus

1. **A project with no heat run.** No heat grid layers are stored. The manifest must list no heat grid rows, the grid export must carry only Population, and `missing_layers` must stay empty. → Task 4 `test_no_heat_rows_without_heat`, Task 5 `test_grid_export_without_heat`.
2. **A heat run in one methodology, then an apply in the other.** Region and area LST must match the pre-change values to 1e-4 under both `legacy_open`/`legacy_ee` and `legacy_v4_16`. The intermediate grid step must be reconstructed lazily when a later run reuses it. → Task 2 `test_pop_lst_values_pinned`.
3. **Two layers on one composite where only one band exists.** The `landsat_hot_season` feature lists `bands`. A missing `albedo` band must drop `heat_albedo` only, not `heat_lst`. → Task 4 `test_composite_layer_without_its_band_is_left_out`.
4. **Saved UI state keyed by old slugs.** Stored layer visibility (`exploreLayerVisibility`, localStorage) holds `grid_cell`. After the change Population must fall back to its default (visible), not vanish. → Task 8 `unknown saved ids fall back to defaults`.
5. **Saved `indicators.display` naming a deleted metric.** Apply must fail naming the key (the display branch's strict check), and the CHANGELOG must say to clear it in Settings. → Task 2 `test_display_naming_deleted_input_fails`.

---

### Task 1: Branch setup

**Files:** none changed.

- [ ] **Step 1:** `git fetch origin && git switch -c feat/heat-inputs-as-layers origin/main && git cherry-pick 1485fd616..claude/relaxed-volhard-993dc7`
- [ ] **Step 2:** `uv run pytest tests/unit/test_published_metrics.py tests/unit/test_urban_heat_indicators.py -q`. Expected: PASS (baseline green).

---

### Task 2: Indicators — delete nine inputs, make the LST grid step intermediate

**Files:**
- Modify: `src/ghsci/indicators/builtins/urban_heat.py` (`HeatInput`, `HEAT_INPUTS`, `_build`)
- Modify: `src/ghsci/indicators/builtins/_rollups.py` (`_heat_rollups`)
- Modify: `src/ghsci/indicators/metrics.py` (`published_metrics`: skip intermediate members; fix the stale heat comment at the "One member a grain" block)
- Modify: `src/ghsci/indicators/decorator.py` (`IndicatorSpec` docstring: the definition)
- Modify: `docs/architecture/08_INDICATOR_AUTHORING.md` (definition and known exceptions at top)
- Modify: `tests/unit/rollup_catalog_baseline.json`, `tests/fixtures/indicators/published_metrics.json`, `tests/unit/test_published_metrics.py` (`HIDDEN_BY_DEFAULT`), `tests/unit/test_urban_heat_indicators.py`, `tests/contract/test_urban_heat_indicators_contract.py`, `tests/integration/test_reuse_key_worker.py`
- Test: `tests/contract/test_urban_heat_indicators_contract.py`

**Interfaces:**
- Produces: `HEAT_INPUTS` holds one row (LST). `HeatInput` gains `result_storage: Literal["persisted", "intermediate"] = "persisted"`, or the LST row is built inline. Pick the smaller diff. `_build` passes `result_storage` through and passes `publication=None` for the LST grid step.
- Produces: the region rollup `pop_urban_heat_land_surface_temp_c` carries `publication=MetricLabel(label="Land surface temperature", summary="How hot the ground gets in the hottest four months.", unit_label="°C")`. That is the exact copy moved from the grid step.
- Produces: `published_metrics()` ignores any family member whose spec has `result_storage == "intermediate"` when picking `shown` grains.

- [ ] **Step 1: Pin current LST values (characterization test, on unchanged code)**

In `tests/contract/test_urban_heat_indicators_contract.py`, add `test_pop_lst_values_pinned`, parametrized over methodology `["legacy_open", "legacy_v4_16"]`. Use the file's existing heat fixture run. Assert the region value of `pop_urban_heat_land_surface_temp_c` and each area value of `area_pop_urban_heat_land_surface_temp_c` equal pinned constants with `pytest.approx(..., abs=1e-4)`. Get the constants by running the test once on unchanged code and printing them. If the file's fixture does not produce custom-area results, pin the region value only, and pin the area value in `tests/integration/test_urban_heat_reapply.py` the same way. Add a second run inside the test that reuses the first run's result sets (the file's reuse helper, or `test_reuse_key_worker.py`'s pattern) and asserts the same constants. That is Review Focus 2.

- [ ] **Step 2: Run it.** `uv run pytest tests/contract/test_urban_heat_indicators_contract.py -k pinned -v`. Expected: PASS on unchanged code.

- [ ] **Step 3: Write the failing catalog tests** in `tests/unit/test_urban_heat_indicators.py`:

```python
def test_only_lst_input_remains_and_is_intermediate():
    specs = {s.slug: s for s in indicator_registry.all_specs()}
    assert [h.slug for h in HEAT_INPUTS] == ["urban_heat_land_surface_temp_c"]
    lst = specs["urban_heat_land_surface_temp_c"]
    assert lst.result_storage == "intermediate" and lst.publication is None
    for gone in ("urban_heat_land_surface_albedo", "urban_heat_ndvi", "urban_heat_ndbi",
                 "urban_heat_local_climate_zone_ordered",
                 "urban_heat_population_density_per_sqkm", "urban_heat_vulnerable_pop_pct",
                 "urban_heat_child_dependency_ratio", "urban_heat_subnational_hdi",
                 "urban_heat_infant_mortality_rate"):
        assert gone not in specs and f"pop_{gone}" not in specs

def test_lst_listed_at_region_only():
    m = {p.key: p for p in published_metrics()}["urban_heat_land_surface_temp_c"]
    assert [g.grain for g in m.grains] == ["region"]
    assert m.label == "Land surface temperature" and m.unit_label == "°C"
```

Also add `test_display_naming_deleted_input_fails`: a project config whose `indicators.display` names `urban_heat_land_surface_albedo` fails validation/apply with that key in the message. Reuse the display branch's existing strict-check test as the template; grep `test_published_metrics.py` and the display tests for it.

- [ ] **Step 4: Run.** `uv run pytest tests/unit/test_urban_heat_indicators.py -v`. Expected: FAIL (nine inputs still registered).

- [ ] **Step 5: Implement.**
  - Delete the nine `HEAT_INPUTS` rows.
  - Make the LST grid step intermediate with no publication.
  - Move its `MetricLabel` and `default_display="shown"` onto the region rollup. `Rollup` has no `default_display`; the default is "shown", so nothing is needed.
  - Reduce `_heat_rollups`' `inputs` to the LST row.
  - In `published_metrics`, skip intermediate members.
  - Replace the stale comment ("a heat input on the index's squares, beside its map on the cell's own pixels") with a current example or delete it.
  - Remove the nine heat slugs from `HIDDEN_BY_DEFAULT`.
  - `AREA_TWINS` / `AREA_COPY_SLUGS` / `AREA_MAPS` derive from `ROLLUPS`. Check that the LST twin is still generated and the others are gone. No hand edit is expected.
  - Write the definition from the spec verbatim into the `IndicatorSpec` docstring and at the top of `08_INDICATOR_AUTHORING.md`, with the known-exceptions list.

- [ ] **Step 6: Regenerate fixtures.** `rollup_catalog_baseline.json` and `published_metrics.json` use the regeneration path each test names in its failure message. Read the diff: only heat-input rows removed, and the LST family showing the region grain only.

- [ ] **Step 7: Run.** `uv run pytest tests/unit/test_urban_heat_indicators.py tests/unit/test_published_metrics.py tests/unit/test_rollup_catalog_snapshot.py tests/contract/test_urban_heat_indicators_contract.py tests/integration/test_reuse_key_worker.py tests/integration/test_urban_heat_reapply.py -q`. Expected: PASS, including `test_pop_lst_values_pinned` unchanged.

- [ ] **Step 8: Commit** `feat(indicators): heat inputs are data, LST grid step intermediate` (stage by path).

---

### Task 3: Registry keyed by layer id; raster keys take the block rule

**Files:**
- Modify: `src/ghsci/spatial/layer_registry.py`
- Modify: `src/ghsci/orchestration/rasters.py` (`attribute_raster_key`, `_grid_wanted`, `composite_sources`; delete `_ATTRIBUTE_RULE`)
- Test: `tests/unit/spatial/test_layer_registry.py` (create), `tests/integration/test_raster_publication.py`

**Interfaces:**
- Produces: `LayerStyle.feature_type: str` (required) and `LayerStyle.unit_label: str | None = None`. `LAYER_REGISTRY: dict[str, LayerStyle]` keyed by the layer ids in the spec's table (`population`, `heat_lst`, …, `heat_infant_mortality`; other entries keep their slug as id and set `feature_type` equal to it).
- Produces: `layer_rule(style: LayerStyle) -> BlockRule` in `layer_registry.py`. It returns `block_rule("count", None)` for `population_total`, else `block_rule(<non-count unit>, "mean")`. Simplest form: `"peak" if style.choropleth_attribute == POPULATION else "mean"`, with a one-line comment citing `block_rule`. Pick whichever keeps `block_rule` the single source of the rule; the test pins the result.
- Produces: `attribute_raster_key(project_backend, attribute: str, rule: BlockRule) -> str | None`.
- Produces: `grid_attribute_layers() -> list[tuple[str, LayerStyle]]`, the registry entries with `feature_type == "grid_cell"` and a `choropleth_attribute`. Tasks 4–6 use it.
- Composite entries: `heat_lst` (band `lst`, `value_unit="celsius"`, `unit_label="°C"`); `heat_albedo` (band `albedo`, `value_unit="index"`); `heat_ndvi` (`s2_hot_season`, band `ndvi`, `value_unit="ndvi"`); `heat_ndbi` (band `ndbi`, `value_unit="index"`). Grid entries `heat_*` set `transport_hint="raster"`, `render_as="fill"`, `choropleth_attribute=INPUT_COLUMNS[k][0]`.
- `TILE_ATTRIBUTES` stays keyed by feature type. Update the module docstring ("keyed by layer id").

- [ ] **Step 1: Write failing tests** in `tests/unit/spatial/test_layer_registry.py`:

```python
def test_every_heat_input_shown_by_exactly_one_layer():
    shown = [s.choropleth_attribute for s in LAYER_REGISTRY.values()] + \
            [s.raster_band for s in LAYER_REGISTRY.values() if s.feature_type.endswith("hot_season")]
    want = {"lst": "lst", "lsa": "albedo", "ndvi": "ndvi", "ndbi": "ndbi"}  # satellite → band
    for k, (key, *_) in INPUT_COLUMNS.items():
        if k == "land": continue
        expected = want.get(k, key)
        assert shown.count(expected) == 1, k
```

`INPUT_COLUMNS` keys are `lst, lsa, ndvi, ndbi, lcz, popd, popv, cdr, shdi, imr, land`; the test checks the grid key **values** (e.g. `ndvi_hot`), not dict keys. Also add:
- `test_layer_ids_and_feature_types` (the spec table's id → feature type, exactly)
- `test_unit_labels`: the deleted metrics' exact strings — `°C`, `albedo (0 to 1)`, `NDVI (-1 to 1)`, `NDBI (-1 to 1)`, `rank (1 to 17)`, `people per km²`, `% of people`, `children per 100`, `deprivation (0 to 100)` ×2 (ASCII hyphen, as in code; the spec table's "−" is typographic)
- `test_layer_rule` (`population` → `"peak"`, `heat_pop_density` → `"mean"`)

- [ ] **Step 2: Run.** Expected: FAIL (`feature_type` missing).

- [ ] **Step 3: Implement** the registry changes. Then update rasters:
  - `attribute_raster_key` takes `rule`.
  - `_grid_wanted` publishes each `grid_attribute_layers()` entry whose `grid.layer(attr)` is not None, with `layer_rule(style)`. This replaces the hardcoded `POPULATION` block.
  - `composite_sources` passes `style.feature_type` to `composite_raster_source` and dedupes by key: two layers of one composite are two bands, so two keys.

- [ ] **Step 4: Run.** `uv run pytest tests/unit/spatial/test_layer_registry.py tests/integration/test_raster_publication.py tests/integration/test_project_lifecycle_rasters.py tests/unit/spatial/test_value_raster.py -q`. Expected: registry tests PASS; raster tests PASS after updating `attribute_raster_key` call sites.

- [ ] **Step 5: Commit** `feat(layers): registry keyed by layer id; raster key carries its rule`.

---

### Task 4: Manifest by id

**Files:**
- Modify: `src/ghsci/api/layers_service.py` (`LayerManifestEntry`, `served_manifest`, `_raster_key_of`, `build_layers_manifest`)
- Test: `tests/contract/test_project_layers_manifest_contract.py`, `tests/contract/test_population_layer_contract.py`, `tests/unit/api/test_layers_manifest_cache.py`

**Interfaces:**
- Consumes: Task 3's `LayerStyle.feature_type`, `unit_label`, `layer_rule`, `attribute_raster_key(…, rule)`.
- Produces: `LayerManifestEntry.id: str` (first field) and `unit_label: str | None = None`. `type_slug` = `style.feature_type`. `MaterializedLayersManifest.raster_keys` keyed by id.
- `_raster_key_of(project_backend, *, style: LayerStyle) -> str | None`: composite → `composite_raster_source(backend, style.feature_type, style.raster_band)`; grid attribute → `attribute_raster_key(backend, attr, layer_rule(style))`. The `slug == "grid_cell"` case is gone.
- `build_layers_manifest`: counts by `style.feature_type`. A grid-attribute layer other than `population` is listed only if `project_backend.grid_layers.digest(attr) is not None`. URLs (`geojson_url`, `tile_url_template`, `pmtiles_url`, archive lookup, `categories`) use `style.feature_type`. `has_data` checks `entry.type_slug != "region"` (unchanged).
- `served_manifest`: look up `raster_keys.get(layer.id)` and `LAYER_REGISTRY.get(layer.id)`.

- [ ] **Step 1: Write failing tests** in `test_project_layers_manifest_contract.py`:
  - `test_two_layers_one_composite`: a stub composite feature with `bands=["lst","albedo"]` gives `heat_lst` and `heat_albedo` entries, both `type_slug == "landsat_hot_season"`, with different `raster_keys`.
  - `test_composite_layer_without_its_band_is_left_out`: `bands=["lst"]` gives `heat_lst` only (Review Focus 3).
  - `test_no_heat_rows_without_heat`: a project with grid and Population but no heat grid layers gives no `heat_*` ids (Review Focus 1).
  - `test_heat_grid_layers_listed_when_stored`: with the `pop_density` grid layer stored, `heat_pop_density` is listed with `type_slug == "grid_cell"` and `unit_label == "people per km²"`.
  - `test_population_raster_key_matches_published_record`: the manifest's `raster_keys["population"]` is in `current_raster_keys(backend).keys`.

- [ ] **Step 2: Run.** Expected: FAIL (`id` missing).
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run** the three test files above. Expected: PASS. Update `test_population_layer_contract.py` assertions from `type_slug == "grid_cell"` identity to `id == "population"`.
- [ ] **Step 5: Commit** `feat(layers): manifest entries carry a layer id`.

---

### Task 5: Routes and grid export

**Files:**
- Modify: `src/ghsci/api/routes/layers.py` (`_layer_or_404`, `get_layer_geojson`, `export_layer`)
- Modify: `src/ghsci/api/layers_service.py` (`choropleth_values` unchanged in signature)
- Test: `tests/contract/test_population_layer_contract.py` (export cases), `tests/integration/test_postgres_layer_export_stream.py` if it pins the export shape

**Interfaces:**
- Produces: `_layer_or_404(type_slug, project_id) -> LayerStyle` resolves a **feature type**. It returns the registry entry whose `feature_type == type_slug`; for `grid_cell` that is `LAYER_REGISTRY["population"]`, explicitly; for a composite, the first entry of that type. It returns 404 when no entry has that feature type.
- Export for `grid_cell` adds, per feature, the value of every `grid_attribute_layers()` attribute **and** every `INPUT_COLUMNS` key except `land` that is stored (`grid_layers.digest(key) is not None`). Property name = the grid key (`lst_c`, `albedo`, …). `missing_layers` lists only keys that are stored but unreadable (`grid_values` raised `GridLayerUnavailable`). `feature_collection(..., attribute=…, values=…)` takes one attribute. Either extend it to `attributes: Mapping[str, Mapping[FeatureId, float|None]]`, or merge the extra properties after the call. Choose the smaller diff.

- [ ] **Step 1: Write failing tests:**
  - `test_grid_export_carries_heat_inputs`: with the ten heat grid layers stored, each feature has `population_total` plus the ten `INPUT_COLUMNS` keys (minus `land`), and `missing_layers` is absent.
  - `test_grid_export_without_heat`: only `population_total`, no `missing_layers` (Review Focus 1).
  - `test_layer_routes_by_feature_type`: `/layers/landsat_hot_season/export` → 200; `/layers/heat_lst/export` → 404 (ids are not URL keys).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the touched test files. Expected: PASS.
- [ ] **Step 5: Commit** `feat(layers): grid export carries the index inputs`.

---

### Task 6: Other registry consumers — audit, class totals, vocabulary

**Files:**
- Modify: `src/ghsci/api/maintenance_service.py` (`audit_curated_integrity`)
- Modify: `src/ghsci/api/routes/indicator_results.py:349` (`LAYER_REGISTRY[grain]` → `LAYER_REGISTRY["population"]` when `grain == "grid_cell"`; keep the existing behaviour for other grains)
- Modify: `src/ghsci/api/vocabulary.py` (`layer.{id}` keys at ~247 and `localized_layers` at ~355 using `layer["id"]`)
- Modify: `src/ghsci/i18n/app/es.json` (and `svelte/messages/es.json` if it holds `layer.*` / `metric.*` keys): rename `layer.grid_cell` → `layer.population`, `layer.landsat_hot_season` → `layer.heat_lst`, `layer.s2_hot_season` → `layer.heat_ndbi`; add Spanish names for the eight new layers; delete `metric.<deleted slug>.*`
- Test: `tests/unit/test_maintenance_service.py`, `tests/integration/test_maintenance.py`, `tests/unit/test_app_vocabulary.py`

**Interfaces:**
- Audit loops `LAYER_REGISTRY.items()`. It uses `style.feature_type` for feature ids, skips a grid-attribute layer whose `grid_layers.digest(attr)` is None, and reports `ChoroplethCoverageIssue(type_slug=style.feature_type, …)`.

- [ ] **Step 1: Write failing tests:**
  - `test_audit_skips_unstored_heat_layers`: no heat layers stored → no coverage issue for `heat_*`.
  - `test_vocabulary_covers_every_layer_id`: every `LAYER_REGISTRY` id has `layer.<id>` in es, and no `layer.grid_cell` remains.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the touched test files. Expected: PASS.
- [ ] **Step 5: Commit** `feat(layers): audit, class totals and names by layer id`.

---

### Task 7: Report reads LST from the grid layer

**Files:**
- Modify: `src/ghsci/reports/build.py` (`MAPS`, `REPORT_SLUGS`, `_read`)
- Modify: `src/ghsci/reports/phase.py` (missing-map check)
- Test: `tests/unit/test_report_build.py`

**Interfaces:**
- `MAPS["land_surface_temperature"]` no longer names an indicator. Keep `MAPS: dict[MapName, str]` for indicator maps. Add `GRID_LAYER_MAPS: dict[MapName, str] = {"land_surface_temperature": INPUT_COLUMNS["lst"][0]}`, and iterate both in the map loop. `AREA_MAPS["land_surface_temperature"]` stays `area_pop_urban_heat_land_surface_temp_c`.
- `_read` also returns grid-layer values. Query `SELECT feature_id, value_numeric FROM observations WHERE attribute_key = ? AND value_numeric IS NOT NULL` for each `GRID_LAYER_MAPS` key, and put them into `results[key]`. The snapshot's `observations` view; `GridLayers.table` writes `feature_id`, `attribute_key`, `value_numeric`.
- `REPORT_SLUGS` adds `pop_urban_heat_land_surface_temp_c` (lineage) and drops `urban_heat_land_surface_temp_c`.
- `phase.py`: when a `GRID_LAYER_MAPS` key is in `snapshot.manifest["files"][OBSERVATIONS_NAME].get("missing_layers", [])`, the map is missing. Raise as the results check does.

- [ ] **Step 1: Write failing tests** in `test_report_build.py`:
  - `test_lst_map_drawn_from_grid_layer`: a snapshot fixture with `lst_c` observations and no `urban_heat_land_surface_temp_c` results still draws the grid LST map.
  - `test_lst_map_missing_when_layer_left_out`: `lst_c` in the observations file's `missing_layers` → `GridLayerUnavailable` naming `lst_c`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest tests/unit/test_report_build.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(reports): LST map reads the grid layer`.

---

### Task 8: Frontend keyed by layer id

**Files:**
- Regenerate: `openapi.json`, `svelte/src/lib/api/schema.d.ts` (the repo's generator; grep the Makefile/package.json for `openapi`)
- Modify:
  - `svelte/src/lib/components/layers/layerCatalog.ts`: `CATALOG_BY_SLUG` → `CATALOG_BY_ID`, entry `slug` → `id`, `rasterTooltip`, `resolveLayerStyle`, `paintLayerIds`, `attrLabel` via the layer's `name` + `unit_label`
  - `GroupedLayers.svelte`
  - `ManifestLayers.svelte`: `{#each}` key = `id`
  - `surfaces.ts`: `topSurface`, `coveredBy` return ids
  - `RasterInputLayer.svelte` and `RasterLegend.svelte`: legend shows `unit_label`; satellite legend line "hot-season composite, at its own resolution" when `type_slug` ends in `_hot_season`
  - `svelte/src/lib/analysis/layersController.svelte.ts:69`: `layer.id === 'population'`
  - `svelte/src/lib/stores/exploreLayerVisibility.ts`: by id
  - `svelte/src/lib/components/map/featureHover.svelte.ts`
  - `svelte/src/lib/analysis/downloads.svelte.ts` and `svelte/src/lib/components/analysis/panels/GroupedDownloads.svelte`: one row per `type_slug`; the grid row is named "Population and heat index inputs" when any `heat_*` grid layer is listed, else "Population"
  - `svelte/tests/e2e/deterministic/artifact-fixtures.ts`
  - The matching `*.test.ts` files (`layerCatalog.test.ts`, `surfaces.test.ts`, `controllers.test.ts`, `GroupedLayers.svelte.test.ts`, `ManifestLayers.svelte.test.ts`, `GroupedDownloads.svelte.test.ts`, `exploreLayerVisibility.svelte.test.ts`, `featureHover.svelte.test.ts`)

**Interfaces:**
- Consumes: manifest entry `id`, `type_slug` (feature type, for URLs), `unit_label`.
- Data fetches (`geojson_url`, tiles, export URL `/layers/{type_slug}/export`) keep `type_slug`.

- [ ] **Step 1: Write failing tests:**
  - `ManifestLayers.svelte.test.ts` "two layers of one feature type both render": `heat_lst` and `heat_albedo`, same `type_slug`; no duplicate-key error, two raster layers.
  - `surfaces.test.ts`: `topSurface` returns `'population'`.
  - `exploreLayerVisibility.svelte.test.ts` "unknown saved ids fall back to defaults": saved `{grid_cell: false}` → `population` visible (Review Focus 4).
  - `GroupedDownloads.svelte.test.ts`: `population` + `heat_pop_density` → one grid row; `heat_lst` + `heat_albedo` → one `landsat_hot_season` row.
  - `layerCatalog.test.ts`: `rasterTooltip` for `heat_child_dependency` shows `children per 100`.
- [ ] **Step 2: Run** `cd svelte && npx vitest run <those files>`. Expected: FAIL.
- [ ] **Step 3: Implement.** Colours for new layers are your choice, distinct within the urban-heat group.
- [ ] **Step 4: Run** the same vitest files, then `npm run check`. Expected: PASS, 0 errors.
- [ ] **Step 5: Commit** `feat(frontend): layers identified by id; heat inputs selectable`.

---

### Task 9: Docs, changelog, full verification

**Files:**
- Modify: `docs/architecture/11_INDICATOR_CATALOG.md` (drop nine inputs, note LST region/area only, point to the layers)
- Modify: `CHANGELOG.md` (Unreleased). Cover:
  - The heat inputs are now map layers.
  - The nine metrics are removed.
  - A full recompute happens after deploy.
  - Saved layer visibility resets.
  - A project whose `indicators.display` names a removed metric fails apply until the entry is cleared in Settings.

- [ ] **Step 1:** Edit the docs.
- [ ] **Step 2:** `make test-fast`. Expected: PASS. The known e2e failure `test_indicator_listing_reflects_computed_status` may still fail; confirm it fails on `origin/main` too before ignoring it.
- [ ] **Step 3:** `cd svelte && npm run check && npm test`. Expected: PASS.
- [ ] **Step 4:** `grep -rn "grid_cell'\]\|CATALOG_BY_SLUG\|_ATTRIBUTE_RULE\|urban_heat_land_surface_albedo" src svelte/src tests`. Expected: no hits (except `grid_cell` as a feature type in URLs and grain checks).
- [ ] **Step 5: Commit** `docs: heat inputs as layers`. Report to the owner; open the PR only on their word.
