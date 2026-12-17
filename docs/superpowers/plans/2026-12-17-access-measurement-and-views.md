# Access as measurement + views — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Retire the 45 destination count indicators, add access for six food & drink
categories, store walking distance per grid cell as the access measurement, write
per-point values to a file for legacy-shaped downloads, and serve threshold / scoring /
aggregation as on-demand views.

**Architecture:** Three layers. Measurement (`grid_distance_<k>_m`, a grid raster) and
published methods (`pop_pct_access_500m_*` etc.) are stored; views are computed per
request on the server by the same scoring and weighting functions the published
indicators use, so a view at the published parameters equals the stored figure by
construction. Per-point values leave the run as one wide Parquet file in the
generation snapshot.

**Tech Stack:** Python 3.12, DuckDB 2.0.1 (`duckdb==2.0.1`, pyproject) + spatial,
pyarrow, FastAPI; SvelteKit / Svelte 5, MapLibre.

**Spec:** `docs/superpowers/specs/2026-12-17-access-measurement-and-views-design.md`

**Review history:** v1 reviewed 2026-12-17 by two adversarial subagents (correctness,
scope). v2 (this) folds every finding that needed no owner decision; changes from v1
are marked *(v2)*.

## Global Constraints

- One branch, one PR at the end (owner decision 2026-12-17). Phases are ordered
  checkpoints: each task commits on the branch; each phase ends with `make lint`,
  `make type-check`, its touched tests green, and a fresh subagent review of the
  phase's diff *(v2)*. One full `make test-fast` + touched svelte suites +
  `npm run check` before the PR.
- Run Python through `.venv/bin/pytest`, `.venv/bin/python`.
- Stage files by path; never `git add -A`.
- Removal rule: anything that exists only for a retired thing is deleted (code, copy,
  tests, fixtures, docs, i18n). Shared machinery stays.
- Published slugs keep their names, methods and storage.
- Food & drink access copy is neutral ("Walking distance to a bar"); never "good".
- One scoring function (`access_scores.score_array` / `grid_accessibility._score`), one
  weighting function (`_kernels.grouped_population_weighted_mean` with the resolver's
  membership/multiplier/null rules). Views call them; nothing re-implements them, in
  Python or TypeScript *(v2)*.
- Views never become stored indicators; non-published view figures carry an
  "exploratory" tag and never reach the scorecard or Compare.
- Published view parameters are read from the published result set's
  `parameters_json`, never assumed 500 m / binary *(v2)*.
- SQL outside `storage/duckdb/` goes through `storage.duckdb.spatial_session` (TID251).
- GeoParquet only through `storage/duckdb/geoparquet` (`write_geoparquet` /
  `write_arrow_geoparquet`).
- Every new route: `openapi.json` + `svelte/src/lib/api/schema.d.ts` regenerated
  (`tests/unit/api/test_openapi_contract_sync.py`) and a route-policy entry
  (`test_route_policy_coverage.py`) *(v2)*.
- Every catalog change regenerates `tests/fixtures/indicators/published_metrics.json`,
  `tests/unit/rollup_catalog_baseline.json` and the counters in
  `tests/unit/test_catalog_execution_contract.py` the way those tests document *(v2)*.
- New UI copy goes to `svelte/messages/{en,es}.json` (+ `es.review.json`); new backend
  copy to `src/ghsci/i18n/app/{en,es}.json` (+ `es.review.json`) *(v2)*.
- Existing projects are recomputed; no compat machinery for retired slugs, but a
  project holding result sets for unregistered slugs must still serve (Task 2).

## Review Focus

1. A cell beyond the search horizon or with no destination: published score 0,
   distance null. The view must count it in the denominator as "no access".
   Pinned in Task 10 (exactness test).
2. A cell partly outside the analysis region, and `population_border_cells="whole"`
   (multiplier dropped): the view weights exactly like the published rollup.
   Pinned in Task 10.
3. A custom-area file whose areas overlap: each area uses its own cell shares.
   Pinned in Task 10.
4. A project with an operator-supplied POI category file: the checklist lists that
   project's categories. Pinned in Task 4.
5. A methodology whose grid access is not the representative-point score
   (`grid_access_from_sample_points`, `all_origin_grid`, or `max_snap_m` set): views
   are unavailable with a reason, and the card's basis note says the map distance and
   the city % come from different supports. Pinned in Tasks 7 and 10.
6. A fully reused indicator run: the per-point file is kept, zero kernel calls.
   Pinned in Task 8.

---

## Phase 1 — Counts out, POIs as a layer

### Task 1: Registry — every destination is routed; six food & drink rows gain access

**Files:**
- Modify: `src/ghsci/indicators/builtins/destinations.py`
- Create: `tests/unit/test_destination_registry.py`

**Interfaces:**
- Produces: `Destination.access: Access` required; `ROUTED == DESTINATIONS` (name kept).
  Removed: `count_noun`, `COUNTED`, `count_slug`, `grid_count_slug`, `per_sqkm_slug`,
  `per_sqkm_per_10kpop_slug`.

- [ ] **Step 1: Failing tests**

```python
from ghsci.indicators.builtins import destinations as d

FOOD_DRINK = {"restaurant", "cafe", "food_court", "fast_food", "pub", "bar"}

def test_every_destination_is_routed():
    assert d.ROUTED == d.DESTINATIONS
    assert all(dest.access is not None for dest in d.DESTINATIONS)

def test_food_and_drink_are_routed_with_neutral_copy():
    rows = {dest.key: dest for dest in d.DESTINATIONS}
    assert FOOD_DRINK <= rows.keys()
    for key in FOOD_DRINK:
        text = f"{rows[key].access.label} {rows[key].access.summary}".lower()
        assert "good" not in text and "healthy" not in text

def test_count_api_is_gone():
    for name in ("COUNTED", "count_slug", "grid_count_slug", "per_sqkm_slug",
                 "per_sqkm_per_10kpop_slug"):
        assert not hasattr(d, name)

def test_poi_rows_match_the_bundled_categories_and_keys_are_unique():
    # ported from test_destination_summaries.py:80-85 (the only such check)
    ...  # POI/category rows' criteria == who_destinations.yaml category ids
         # (pt_any excepted as today); keys unique
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_destination_registry.py -v` — FAIL.
- [ ] **Step 3: Edit `destinations.py`**: drop `count_noun` + counted validator branch;
  `access: Access` required; delete count helpers, `COUNTED`, their `__all__`
  entries and docstring paragraph; `_poi(key, criterion=None, **access)`; give the six
  rows `Access(phrase="<noun>", label="Walking distance to a <noun>", summary="Whether
  a <noun> is within a short walk.")`.
- [ ] **Step 4: Run** — PASS after Task 2. **Step 5:** commit with Task 2.

### Task 2: Delete the count families and the Destinations topic

**Files:**
- Modify: `src/ghsci/indicators/builtins/city_profile.py`,
  `src/ghsci/indicators/builtins/custom_areas.py`,
  `src/ghsci/indicators/_metric_labels.py`,
  `src/ghsci/i18n/app/es.json` + `es.review.json` (`topic.destinations`),
  `docs/architecture/11_INDICATOR_CATALOG.md` (remove count rows; add the six
  categories), `docs/adr/0021-one-cell-transfer-rule.md`, `CHANGELOG.md`
- Delete: `tests/unit/test_destination_summaries.py`,
  `tests/integration/test_destination_summaries_worker.py`,
  `tests/unit/test_city_profile_destinations.py`
- Modify tests: area-count tests in `tests/unit/test_custom_area_kernels.py`;
  dest-count figures in `tests/integration/test_custom_areas_add_up.py`;
  `test_block_rule.py`, `test_indicator_families.py`, `test_indicator_outputs.py`,
  `test_intersection_candidates.py`, `test_accessibility_producers.py`,
  `test_grid_accessibility.py` (retarget to live slugs); catalog fixtures/baselines.

- [ ] **Step 1: Failing tests** (add to `test_destination_registry.py`)

```python
def test_no_destination_count_slug_or_topic_left():
    specs = list(indicator_registry.all_specs())
    assert not [s.slug for s in specs if re.search(r"dest_count|dest_per_sqkm", s.slug)]
    assert all(str(s.category) != "destinations" for s in specs)

def test_food_and_drink_get_the_full_access_family():
    slugs = {s.slug for s in indicator_registry.all_specs()}
    for key in FOOD_DRINK:
        assert {f"sp_distance_{key}_m", f"sp_access_{key}_score",
                f"pct_access_500m_{key}_score", f"pop_pct_access_500m_{key}_score",
                f"area_pop_pct_access_500m_{key}_score"} <= slugs
```

  Plus, in `tests/integration`, `test_project_with_retired_slug_results_still_serves`:
  a project DB holding a succeeded result set for `dest_count_bar` serves
  `GET /layers`, the indicator list and the report without error *(v2)*.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Delete** in `city_profile.py`: `_DESTINATION_POINTS`,
  `_destination_points`, `_grid_destinations`, `_region_destinations`,
  `_destination_count`, `_destination_ratios`, their `POINT_COUNTS` / `RATIOS`
  entries, imports, docstring lines. In `custom_areas.py`: `_DestCount`,
  `_DEST_COUNTS`, `_dest_count_kernel`, `_build_dest_count`, registration, imports.
  `Topic.DESTINATIONS`. ADR 0021: one line "`grid_dest_count_*` retired 2026-12".
- [ ] **Step 4: Grep gate** —
  `grep -rnE "dest_count|dest_per_sqkm|count_slug|count_noun|COUNTED|Topic\.DESTINATIONS|topic\.destinations" src tests svelte/src svelte/messages docs/architecture`
  returns only dated plans/specs and the CHANGELOG entry.
- [ ] **Step 5: Run** touched tests + `make lint type-check` — PASS.
- [ ] **Step 6: Commit** Tasks 1+2 by path:
  `feat(indicators): retire destination counts, route food & drink`.

### Task 3: Frontend — drop the Destinations topic

**Files:** `svelte/src/lib/components/indicators/families.ts`,
`svelte/src/lib/components/project/home/citySummary.ts` (`OVERVIEW_SKIPS`),
`svelte/src/lib/test/topics.ts`, and the tests naming the topic or a count slug:
`scale.test.ts`, `areaModel.test.ts`, `CitySummary.svelte.test.ts`,
`compare.test.ts`, `settings-indicators.svelte.test.ts`, `indicatorModel.test.ts`,
`IndicatorsPanel.svelte.test.ts`, `analysis-page.svelte.test.ts`, `logical.test.ts`;
`schema.d.ts` regenerated. Keep the layer theme `destinations`.

- [ ] **Step 1:** Edit. **Step 2: Grep gate** —
  `grep -rnE "dest_count|dest_per_sqkm|'destinations'" svelte/src` returns only the
  layer theme. **Step 3: Run** `cd svelte && npx vitest run && npm run check` — PASS.
- [ ] **Step 4: Commit** by path.

### Task 4: POI layer — colour and checklist by category

**Files:**
- Modify: `src/ghsci/spatial/layer_registry.py` (`poi`: `cluster=False`),
  `src/ghsci/api/layers_service.py` (categories on the `poi` entry, computed when the
  manifest is materialized at publication), `svelte/src/lib/components/layers/layerCatalog.ts`,
  `svelte/src/lib/components/layers/paint.ts`,
  `svelte/src/lib/components/analysis/panels/MapLayersPanel.svelte`,
  `svelte/src/lib/stores/exploreLayerVisibility.ts`, `svelte/messages/{en,es}.json`
- Create: `tests/unit/test_layers_manifest_poi_categories.py`,
  `svelte/src/lib/components/layers/poiCategories.test.ts`

**Interfaces:**
- API: `poi` manifest entry gains `categories: list[PoiCategory]`,
  `PoiCategory = {id: str, label: str}`, sorted by label, distinct over the project's
  current POI features (`category_id`, `category_label`).
- TS: `poiColorExpression(categories: PoiCategory[]): ExpressionSpecification`;
  `poiFilter(hidden: ReadonlySet<string>): FilterSpecification | null`.

- [ ] **Step 1: Failing backend test** — POIs `bar` + custom `kiosk` →
  `[{"id":"bar","label":"Bar"},{"id":"kiosk","label":"Kiosk"}]`; no POIs → `[]`;
  the `poi` layer spec has `cluster is False`.
- [ ] **Step 2: Failing TS test** — `poiFilter(new Set())` is `null`;
  `poiFilter(new Set(["bar"]))` equals
  `["!", ["in", ["get", "category_id"], ["literal", ["bar"]]]]`; `poiColorExpression`
  is a `match` on `["get","category_id"]` with distinct colours and a fallback.
- [ ] **Step 3: Run both** — FAIL. **Step 4: Implement** (categorical palette from the
  project's colour tokens; checklist = swatch + label; no counts).
- [ ] **Step 5: Run** — PASS. **Step 6: Verify in the app**: colours per category,
  unticking hides it at every zoom. Screenshot.
- [ ] **Step 7: Commit**; phase 1 checkpoint (lint, type-check, touched tests, phase
  review).

---

## Phase 2 — Access catalog

### Task 5: Delete the street-point district share

**Files:** `src/ghsci/indicators/builtins/custom_areas.py` (access rows of
`_POINT_MEANS`; `_ACCESS_PHRASES` — verified used only there), catalog fixtures.

- [ ] **Step 1: Failing test** — no slug starts with `area_pct_access_500m_`; every
  `area_pop_pct_access_500m_*` exists. **Step 2:** FAIL. **Step 3:** delete.
  **Step 4:** PASS. **Step 5:** commit.

### Task 6: `grid_distance_<k>_m` — the stored measurement

**Files:**
- Modify: `destinations.py` (`grid_distance_slug(key) -> f"grid_distance_{key}_m"`),
  `grid_accessibility.py`, `_params.py` (`GridDistanceParams`),
  `src/ghsci/indicators/config.py` (horizon seeding)
- Create: `tests/unit/test_grid_distance.py`

**Interfaces:**
- `GridDistanceParams(BaseModel)`: `accessibility_distance_m: PositiveFloat = 1500.0`
  only *(v2)*.
- `indicators/config.py`: an `accessibility_distance_m` override on
  `pct_access_500m_<k>_score` is seeded into `grid_distance_<k>_m` (and vice versa
  only if the score has none), so both share one search *(v2)*.
- `_prepare_grid_routing(ctx, inputs, *, origin_support:
  Literal["methodology", "representative"] = "methodology")` — new parameter; the
  `"grid_network_origins"` cache key gains the resolved origin support *(v2)*.
- `_distance_rows(routing, node_distances, params) -> Iterable[IndicatorResultRow]`
  beside `_score_rows`.
- Slug per routed destination: `result_grain="grid_cell"`, `unit="m"`,
  `valid_min=0.0`, `aggregation_method="mean"`, `category=Topic.ACCESS`,
  `metric_family=score_slug(k)`. Value = metres from the cell's representative street
  point under the project's methodology routing; `None` beyond the horizon or with no
  destination (lineage `reason` as the score rows); lineage `origin:
  "representative_point"`.
- `grid_distance_pt_any_m` (in `composites.py` beside the `pt_any` score): inputs with
  `projection="values_with_nulls"`; min treating `None` as +inf; `None` only when both
  are `None` *(v2)*.

- [ ] **Step 1: Failing tests**
  - `test_grid_distance_is_the_distance_the_score_cuts` — cell 320 m away: distance
    320.0, score 100.0.
  - `test_beyond_horizon_and_no_destination_are_null_not_zero`.
  - `test_one_search_serves_score_and_distance` — one `IndicatorContext`,
    `nearest_destination_field` patched counter == 1.
  - `test_representative_origin_under_every_methodology` — under `legacy_v4_16` and
    `v1` the lineage `origin == "representative_point"` and the origin count equals
    the cell count *(v2: not equal numbers — routing differs by methodology)*.
  - `test_origin_cache_key_separates_supports` — under `v1`, running the score
    (street samples) then the distance (representative) yields different origin sets.
  - `test_pt_any_distance_is_the_min_with_nulls` — (None, 400) → 400; (None, None) →
    None; (300, 200) → 200.
  - `test_horizon_override_is_shared` — override on the score's horizon reaches the
    distance slug's params.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_grid_distance.py -v` — FAIL.
- [ ] **Step 3: Implement** via `register_from_table(ROUTED, _build_distance, ...)`.
- [ ] **Step 4: Run** + `tests/unit -k "grid_access or accessibility"` — PASS.
- [ ] **Step 5: Las Palmas gate**: run the compute; record `RunScopedArtifactCache`
  evictions (`max_entries=32`, FIFO). If any, raise `max_entries` with a comment
  naming the count of shared entries *(v2)*.
- [ ] **Step 6: Commit** by path.

### Task 7: "Access to X" card shows grid distance + city share

**Files:** `access_scores.py` (drop `publication`), `grid_accessibility.py`
(publication on `grid_distance_<k>_m`: `unit_label="% with access"`,
`grid_unit_label="metres to the nearest"`), `composites.py` (same move for
`pt_any`), `src/ghsci/i18n/app/{en,es}.json` + `es.review.json` (the
`grid_unit_label` strings), `_metric_labels.BASIS_NOTES` (a note for the mixed-support
case), `svelte/src/lib/choropleth` (a fixed scale for unit `m`, low = good, ramp
direction stated in the legend), fixtures.
- Create: `tests/unit/test_published_access_metrics.py`

- [ ] **Step 1: Failing tests** — for every routed key and `pt_any`: grid grain is
  `grid_distance_<k>_m`, region grain is `pop_pct_access_500m_<k>_score`;
  `pct_access_500m_<k>_score` in no published grain; under a methodology with
  `grid_access_from_sample_points` the region grain's `basis_note` states the map is
  the representative-point distance and the % is a per-point mean *(v2)*.
- [ ] **Step 2:** FAIL. **Step 3:** move the publications. **Step 4:** PASS +
  `-k metric`.
- [ ] **Step 5: Verify in the app**: metres on the map, % for the city; the report's
  grid maps keep `pct_access_*` 0/100 on purpose (legacy report parity,
  `reports/build.py:84-90`) — note it in the PR *(v2)*; scorecard unchanged.
- [ ] **Step 6: Commit**.
- [ ] **Step 7: Cost gate (Rome or London)** *(v2)*: indicator-phase wall time and
  peak RSS before vs after (9 → 15 routed categories); numbers into the PR.

### Task 7b: One card per idea — unpublish the duplicates *(owner decision 2026-12-17)*

**Files:** `src/ghsci/indicators/builtins/_rollups.py` (drop `publication` from the
four `weighting="none"` simple averages: `mean_walkability`, `mean_daily_living`,
`mean_nh_pop_density`, `mean_nh_intersection_density`), `destinations.py`
(`Destination.published: bool = True`; `False` on `pt_osm_any` and `pt_gtfs_any`),
`grid_accessibility.py` (publication only when `dest.published`), fixtures,
`svelte` tests naming those cards.

- They keep computing: `pt_any` reads the OSM and GTFS scores, the legacy downloads
  read the averages, the region/area figures stay stored and exportable.

- [ ] **Step 1: Failing test** (`test_published_access_metrics.py`) — no published
  metric has a grain among the four `mean_*` slugs or `*_pt_osm_any_*` /
  `*_pt_gtfs_any_*`; the slugs are still registered; `pt_any`,
  `pt_gtfs_freq_20`, `pt_gtfs_freq_30` stay published.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit;
  phase 2 checkpoint.

---

## Phase 3 — Per-point file + legacy-shaped downloads *(v2: before views)*

### Task 8: Write `sample_point_results.parquet` (wide) from the run

**Files:** `src/ghsci/orchestration/orchestrator.py` (before `ephemeral_results.clear()`,
non-cancelled dispatch), `src/ghsci/indicators/_ephemeral.py`,
`src/ghsci/spatial/snapshots.py`, `src/ghsci/orchestration/publication.py`
- Create: `tests/unit/test_sample_point_results_file.py`

**Interfaces:**
- `RunScopedEphemeralResults.held_values() -> dict[str, dict[Any, float | None]]` —
  values present this run only; **never forces a thunk** *(v2)*.
- `snapshots.SAMPLE_POINT_RESULTS_NAME = "sample_point_results.parquet"`. **Wide** *(v2)*:
  `feature_id` + one `double` column per sample-grain slug; file KV metadata
  `{slug: result_set_id}`; identity = the sorted sample-grain result-set ids.
- Write path: build per-column arrow arrays slug by slug; a column whose set this run
  only holds as a thunk is copied from the previous generation file's column with the
  same result-set id; if absent there, the file is not written and the manifest entry
  records `missing_reason`. Identity unchanged → kept / linked
  (`_link_from_another_generation`), nothing rebuilt.
- **Delete the `GHSCI_PERSIST_SAMPLE_GRAIN` row path** *(owner decision 2026-12-17)*:
  `_ephemeral.persist_sample_grain_override`, `_OVERRIDE_ENV`, the worker branch
  (`worker.py:372`) and the prune's override case; docs
  `08_INDICATOR_AUTHORING.md`, `09_INDICATOR_LIFECYCLE.md`; CHANGELOG. Its users read
  the file instead: `tests/sweep/{driver,invariants,models}.py`,
  `tests/e2e/test_reference_project_layout_parity.py`,
  `tests/integration/test_workflow_indicator_resume.py`,
  `tests/integration/test_ephemeral_sample_grain.py`,
  `tests/unit/test_indicator_contract_regressions.py` (delete tests that only protect
  the switch). Grep gate: `grep -rn GHSCI_PERSIST_SAMPLE_GRAIN` returns only the
  CHANGELOG entries.
- No snapshot when the generation is not set (`publication.py:142`, PMTiles off): no
  file; downloads answer 409 with that reason.

- [ ] **Step 1: Failing tests** — fresh stub-chain run: manifest lists the file, one
  row per sample point, one column per sample-grain slug; fully reused run: zero
  kernel calls (patched counter), file kept *(v2)*; partially reused run: reused
  columns copied, recomputed columns new; cancelled run: none.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.
- [ ] **Step 5: Measure** file size + write seconds on Las Palmas and Rome/London.
- [ ] **Step 6: Commit**.

### Task 9: Legacy-shaped downloads

**Files:** create `src/ghsci/api/legacy_export.py`; a route beside
`indicator_results.py`; `DownloadPanel.svelte`; messages; openapi/schema/route policy.
- Create: `tests/integration/test_legacy_export.py`

**Interfaces:**
- `GET /api/v1/projects/{project_id}/exports/legacy/{layer}?format=geoparquet|gpkg`,
  `layer ∈ {indicators_region, indicators_grid, indicators_sample_points}`, under any
  methodology; file metadata stamps methodology + version as `/export` does
  (`indicator_results.py:432`) *(v2)*.
- `LEGACY_COLUMNS: dict[str, str]` in `legacy_export.py`, one table: sample points
  `sp_nearest_node_<k>` ← `sp_distance_<k>_m`, `sp_access_<k>_score`,
  `sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`,
  `sp_daily_living_score`, `sp_walkability_index`; grid ← `pct_access_500m_*` and the
  other legacy grid columns per legacy `indicators.yml` output section (not
  `grid_distance`) *(v2)*; region ← the published region slugs.
- Under `legacy_v4_16`, `sp_nearest_node_*` is rounded to Int64 and null beyond the
  legacy cutoff, as legacy writes it (`_11_neighbourhood_analysis.py:448-451`);
  otherwise float metres *(v2)*.
- Sample-point download = the snapshot's `sample_point` GeoParquet joined on
  `feature_id` with the wide file, columns renamed — no pivot. `geoparquet` via
  `write_geoparquet`; `gpkg` via `COPY … (FORMAT GDAL, DRIVER 'GPKG')` in a
  `spatial_session` with `geometry_always_xy=true`, temp file streamed, never kept.
- 409 when the generation has no snapshot or no per-point file (reason in the
  problem body); unknown layer 404.

- [ ] **Step 1: Failing test** (synthetic city of `test_custom_areas_add_up.py`): each
  layer has the legacy columns, CRS `OGC:CRS84`, sample-point distances equal the
  run's; `gpkg` opens with pyogrio with the same columns; 404 / 409 cases.
- [ ] **Step 2:** FAIL. **Step 3:** implement + Download panel rows. **Step 4:** PASS.
- [ ] **Step 5: Measure** GeoPackage conversion time for the largest city available.
- [ ] **Step 6: Commit**; phase 3 checkpoint.

---

## Phase 4 — Views

### Task 10: The view function + exactness (first) *(v2: server-side, no histogram)*

**Files:**
- Create: `src/ghsci/indicators/access_views.py`
- Modify: `src/ghsci/indicators/_input_resolver.py` (extract its weighting rules as
  importable functions, behaviour unchanged), `custom_areas.py` (extract
  `area_cell_shares(areas, cells, network_crs, *, basis) -> dict[FeatureId,
  dict[FeatureId, float]]`, context-free; `_read_cell_shares` calls it)
- Create: `tests/integration/test_access_view_exactness.py` (Tier 4, synthetic city of
  `test_custom_areas_add_up.py`), `tests/unit/test_access_views.py`

**Interfaces:**

```python
class AccessView(BaseModel):                     # extra="forbid"
    threshold_m: int                             # 50 ≤ T ≤ horizon
    scoring: Literal["binary", "soft_threshold"]
    slope: float | None = None
    statistic: Literal["share_within", "median_distance"]

def region_view(project_backend, key: str, view: AccessView) -> dict[FeatureId, float | None]
def area_view(project_backend, key: str, area_file_id: str, view: AccessView) -> dict[FeatureId, float | None]
def published_view(project_backend, key: str) -> AccessView   # from parameters_json
def views_available(methodology) -> tuple[bool, str | None]
```

  `share_within`: per cell `score_array(distance, params)` (null distance → 0, as the
  published score), then `grouped_population_weighted_mean` with the resolver's
  members (containment edges), weights, multipliers (dropped under
  `population_border_cells="whole"`) and `keep_null_weights` rule.
  `median_distance`: population-weighted median of the same members/weights; `None`
  ("> horizon") when it falls beyond. `views_available` is false when
  `grid_access_from_sample_points`, `all_origin_grid` or `max_snap_m` is set.

- [ ] **Step 1: Failing exactness test** — for every routed key and `pt_any`:
  `region_view(published_view)` == stored `pop_pct_access_500m_<k>_score` to 1e-9;
  for an overlapping custom-area file, `area_view` == each
  `area_pop_pct_access_500m_<k>_score`; a project overriding `threshold_m=400` and
  `scoring="soft_threshold"` still matches; with `population_border_cells="whole"`
  still matches.
- [ ] **Step 2: Failing unit tests** — `d == 500.0` counts at T=500; null distance
  in the denominator; median beyond horizon is `None`; `views_available` false for
  `legacy_v4_16`, `v1`.
- [ ] **Step 3: Run both** — FAIL. **Step 4:** implement. **Step 5:** PASS, plus the
  resolver's and custom areas' existing tests unchanged.
- [ ] **Step 6: Commit**.

### Task 11: View endpoint

**Files:** create `src/ghsci/api/routes/access.py`; openapi/schema/route policy.
- Create: `tests/integration/test_access_view_api.py`

**Interfaces:**
- `GET /api/v1/projects/{project_id}/access/{key}/view?unit=region|area:<file_id>&threshold_m=&scoring=&slope=&statistic=`
  → `{"key","unit","published": AccessView, "exploratory": bool,
  "views_available": bool, "reason": str|null, "groups":[{"feature_id","name","value"}]}`.
  `exploratory` is false only when the request equals `published`. Missing params
  default to `published`. RFC 9457: unknown key / area file 404; no published
  indicator run 409; `threshold_m` > horizon 422.

- [ ] **Step 1: Failing test** — defaults return the stored figures with
  `exploratory: false`; T=800 returns `exploratory: true`; London-size synthetic grid
  (200 k cells) answers under 1 s locally; error cases.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit.

### Task 12: Explore controls and map threshold paint

**Files:** create `svelte/src/lib/api/access.ts`, `svelte/src/lib/analysis/accessView.ts`
(+ test); modify the access card component, `svelte/src/lib/map/valueRaster.ts`,
messages.

**Interfaces:**
- `thresholdStops(thresholdM: number, encoding): ColorReliefStops` — two runs split at
  `code(T)` (ADR 0027 encoding).
- `thresholdPaintAllowed(zoom: number, exactZoom: number): boolean` — true only at or
  above the exact zoom *(v2)*.

- [ ] **Step 1: Failing tests** — `thresholdStops` splits at `code(T)`;
  `thresholdPaintAllowed` false below the exact zoom.
- [ ] **Step 2:** FAIL. **Step 3: Implement** the card: Published | Explore (threshold
  slider 50…horizon step 50, debounced 250 ms; scoring; statistic share / median;
  unit city / area file). Figures come only from the endpoint (no client math).
  Explore figures carry "exploratory"; disabled with `reason` when
  `views_available` is false; area figures carry a one-line note that they depend on
  the uploaded area file (MAUP) *(v2)*. Map: gradient by default; threshold paint only
  at or above the exact zoom, below it the gradient with "zoom in to apply the
  threshold" *(v2)*.
- [ ] **Step 4:** PASS + `npm run check`. **Step 5: Verify in the app**: slider
  recolours the map with no tile request at cell zoom, city % follows (one debounced
  request); at the published parameters the Explore figure equals the published one.
  Screenshot.
- [ ] **Step 6: Commit**; phase 4 checkpoint; `make test-fast` + svelte suites +
  `npm run check`; open the one PR with the gate numbers from Tasks 6, 7, 8, 9.

---

## Left out on purpose *(v2)*

- Views under `legacy_v4_16` / `v1` from the per-point file: named follow-up.
