# Dynamic Access Threshold Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Readers explore access at any walking threshold up to a research-backed search limit, on every project. A square is the average of its sample points under every method, and legacy is the 500 m case.

**Architecture:**
- **Delete the `v1` methodology** and the representative-point grid path. Every method then scores squares as legacy does: the mean of the access scores of the sample points in each square.
- **Store sample-point distances out to one project search limit** (default 2,000 m). Under `legacy_v4_16` the walking leg cap takes that same value.
- **Views score the stored sample-point distances at any threshold T** and aggregate them with the existing kernels.
- **The square map at T is a value raster the server writes on demand.** It is served through the existing raster route and painted like the published `pct_access_500m_*` square map.
- **A compact one-row `MapRangeControl`** replaces the old threshold UI.

**Tech Stack:** Python 3.12, FastAPI, DuckDB (+ Postgres edition), numpy/rasterio, rustworkx/scipy; SvelteKit (Svelte 5 runes), MapLibre `color-relief` value rasters (ADR 0027/0028), shadcn-svelte, vitest, paraglide messages.

**Spec:** `docs/superpowers/specs/2026-12-18-dynamic-access-threshold-design.md`

## Global Constraints

- **Branch and worktree:** branch `fix/access-card-quiet` in worktree `/Users/rschifan/Desktop/projects/ghsci-access-views`. **One PR at the end.** Never write to `/Users/rschifan/Desktop/projects/ghsci` (the owner's checkout).
- **Git:**
  - stage specific paths, never `git add -A`;
  - commit messages are Conventional Commits;
  - no push until the owner asks.
- **Tooling:** run Python through `.venv/bin/python` / `.venv/bin/pytest` (DuckDB ≥ 1.5).
- **Tests:**
  - while working, run only the touched tests;
  - run the full `make test-fast` and the frontend `npm run check && npm run lint && npx vitest run` once, before the PR.
- **Search limit:** default `2000` m, allowed range `500`–`3000` m. Project setting `access_scores.search_limit_m`.
- **Published threshold stays per slug** (`threshold_m`, default `500`). It is never project-wide.
- **Slider:**
  - range: 100 m to the search limit, step 50 m;
  - snap dots at 5, 10, 15, 20 and 25 min, with minutes = metres ÷ 80;
  - the thumb snaps to a dot when released within 80 m (1 min) of it.
- **Explanation sentence, exact copy (en):** `{share} of residents live within {distance} (about {minutes} min on foot) of the nearest {destination}, walking along streets.` `{share}` and `{distance}` are bold. Translate in `es.json`, and add `es.review.json` entries the same way as the existing keys.
- **Not shown in the control:** no category label, no icon, no official-value marker.
- **Legend:**
  - title `People within {distance} of {destination}`;
  - a 0–100 % colour bar;
  - nothing else.
- **No compatibility machinery:** existing projects are recomputed (owner's rule). Built-in example drift is handled by `reconcile_builtin_examples`.
- **Loader spec parity:** any loader spec that changes is updated in the same PR (`tests/unit/test_loader_spec_parity.py`).
- **Removal:** dead code AND the tests that only protected retired behaviour are deleted, not skipped.

## Review Focus

1. **Square with no sample point:** no value, drawn empty, never 0. Pinned in Task 4 (`test_square_without_sample_point_has_no_value`).
2. **Threshold above the search limit:** the view answers 422, and the slider cannot go past `horizon_m`. Pinned in Task 7 (`test_view_threshold_beyond_limit_is_422`) and Task 8 (`max equals horizon`).
3. **A category with no destination in the area:** under `legacy_v4_16` (`absent_category_score="nan"`) squares have no value; under `legacy_v0` they score 0. This holds in the stored figure and in the view at T. Pinned in Task 5 (`test_view_absent_category_follows_methodology`).
4. **`pt_any`:** each point takes the nearer of its two sources before scoring, at T too. Pinned in Task 5 (`test_view_pt_any_takes_nearer_source`).
5. **Fast slider drags:** requests are debounced, and a late response for an old T never overwrites a newer T. Pinned in Task 9 (`ignores a stale response`).

---

### Task 0: Commit the legend-text removal already on the branch

**Files:** the 7 modified files listed by `git status` (`svelte/messages/{en,es,es.review}.json`, `AccessExplore.svelte`, `AccessExplore.svelte.test.ts`, `GraduatedLegendImplementation.svelte`, `analysis/+page.svelte`).

- [ ] **Step 1:** `cd svelte && npx vitest run src/lib/components/analysis src/lib/components/layers`. Expected: all pass.
- [ ] **Step 2:** Commit those 7 paths by name:

```bash
git commit -m "fix(analysis): drop the access card's explanatory text and the reversed-scale note" -- svelte/messages/en.json svelte/messages/es.json svelte/messages/es.review.json svelte/src/lib/components/analysis/AccessExplore.svelte svelte/src/lib/components/analysis/AccessExplore.svelte.test.ts svelte/src/lib/components/layers/GraduatedLegendImplementation.svelte "svelte/src/routes/projects/[project_id]/analysis/+page.svelte"
```

### Task 1: Remove the `v1` methodology (backend)

**Files:**
- Modify: `src/ghsci/indicators/methodology.py`, `src/ghsci/settings/project_config.py:137`, and every module that reads a field deleted below.
- Delete or modify tests: every test that sets `methodology="v1"` or asserts a v1-only field (about 30 files; `grep -rln "v1" tests | xargs grep -ln "methodology"`).

**Interfaces:**
- **Produces:**
  - `MethodologyVersion = Literal["legacy_v0", "legacy_v4_16"]`;
  - `ProjectConfig.methodology: Literal["legacy_v0", "legacy_v4_16"]`.

- [ ] **Step 1: Write the failing test** in `tests/unit/test_methodology.py`:

```python
def test_only_two_methodologies():
    assert set(_POLICIES) == {"legacy_v0", "legacy_v4_16"}
    with pytest.raises(ValidationError):
        make_project_config(methodology="v1")
```

- [ ] **Step 2:** Run `.venv/bin/pytest tests/unit/test_methodology.py::test_only_two_methodologies -v`. Expected: FAIL.
- [ ] **Step 3: Delete the `"v1"` policy and the `Literal` entries.** For each of these fields:
  - `connector_charging`;
  - `offset_unit_scaling`;
  - `max_snap_m`;
  - `component_min_nodes`;
  - `edge_intersection_truncation`;
  - `gtfs_coverage_gate`;
  - `all_origin_grid`;
  - `gtfs_interpolate_stop_times`;
  - `gtfs_extended_route_types`;
  - `gtfs_coverage_model`.

  Run `grep -rn "<field>" src/ghsci`. If both remaining policies hold the same value, delete the field from `MethodologyPolicy` and inline that value at every reader, deleting the dead branch. If they differ, keep it.
- [ ] **Step 4: Delete or rewrite the affected tests.** Delete tests that only protect v1 behaviour. Rewrite a test that used v1 to reach a shared code path onto `legacy_v0`.
- [ ] **Step 5:** Run `.venv/bin/pytest tests/unit tests/contract -q -x -k "methodology or accessibility or gtfs or network"`, then `.venv/bin/mypy --strict src/ghsci` and `make lint`. Expected: PASS, 0 errors.
- [ ] **Step 6: Commit:** `refactor(methodology): remove the unused v1 methodology and its settings`.

### Task 2: Remove the `v1` methodology (frontend, docs)

**Files:**
- Modify:
  - `svelte/src/lib/stores/project/types.ts:36`;
  - `svelte/src/lib/components/aggregation/AggregationEditor.svelte` (picker option and the `method === 'v1'` branch);
  - `svelte/src/lib/components/map/tooltip.ts` (v1 coverage-gate wording);
  - `svelte/messages/{en,es,es.review}.json` (`aggregation_method_v1`);
  - `docs/architecture/CONFIGURATION_REFERENCE.md`;
  - `docs/architecture/specs/loaders/gtfs.md`.
- Test: `AggregationEditor.svelte.test.ts`, `tooltip.test.ts`.

- [ ] **Step 1:** In `AggregationEditor.svelte.test.ts`, replace the v1 cases with `it('offers exactly legacy_v0 and legacy_v4_16')`. It asserts the picker's options are those two.
- [ ] **Step 2:** Run `npx vitest run src/lib/components/aggregation`. Expected: FAIL.
- [ ] **Step 3: Remove the option, the type member, the message key and the tooltip wording.** If the coverage gate is gone after Task 1, also remove the gate from `tooltip.ts` and drop its tests. Then update both docs, and run `npm run gen:api` (or the repo's schema script) so `schema.d.ts` matches.
- [ ] **Step 4:** Run `npx vitest run src/lib/components/aggregation src/lib/components/map`, `.venv/bin/pytest tests/unit/test_loader_spec_parity.py -q` and `npm run check`. Expected: PASS (only the 4 known `src/routes/preferences` check errors).
- [ ] **Step 5: Commit:** `refactor(ui): drop the v1 methodology option and docs`.

### Task 3: One project search limit; the legacy leg cap follows it

**Files:**
- Modify:
  - `src/ghsci/settings/accessibility.py` (`AccessScoresConfig`);
  - `src/ghsci/indicators/config.py` (seed);
  - `src/ghsci/indicators/builtins/_params.py`, `_accessibility_config.py` (default `2000.0`);
  - `src/ghsci/indicators/methodology.py` (`destination_leg_cap_m: float | None` → `destination_leg_capped: bool`);
  - `src/ghsci/indicators/builtins/_accessibility_core.py:713` (the cap is `max_distance_m`).
- Test: `tests/unit/test_indicator_config.py` (or the existing seed test file), `tests/unit/test_accessibility_core.py`.

**Interfaces:**
- **Produces:**
  - `AccessScoresConfig.search_limit_m: int = Field(2000, ge=500, le=3000)`, seeded as `accessibility_distance_m` into every slug whose parameters model declares that field;
  - `MethodologyPolicy.destination_leg_capped: bool` (`legacy_v4_16`: `True`);
  - `distances_from_snaps(rx_graph, snaps, max_distance_m, policy)` bounds the leg by `max_distance_m` when `policy.destination_leg_capped`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_search_limit_seeds_every_distance_param():
    cfg = make_project_config(access_scores={"search_limit_m": 2500})
    params = indicator_params_by_slug(cfg, scheduled_slugs())
    assert {p["accessibility_distance_m"] for p in params.values() if "accessibility_distance_m" in p} == {2500.0}

def test_search_limit_default_and_bounds():
    assert AccessScoresConfig().search_limit_m == 2000
    for bad in (499, 3001):
        with pytest.raises(ValidationError):
            AccessScoresConfig(search_limit_m=bad)

def test_leg_cap_is_the_search_limit():
    # one seed at node 0 on a 1,000 m path graph, offset 0: under legacy_v4_16 a node 800 m away is
    # reached with max_distance_m=2000 and not with max_distance_m=500.
    ...
    assert math.isfinite(d2000[node_800]) and math.isinf(d500[node_800])
```

- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Add the field and the seed next to `scoring`/`slope`, at `config.py:124`. An explicit per-slug override still wins.
  - Change the `accessibility_distance_m` defaults to `2000.0`.
  - Replace `destination_leg_cap_m` with `destination_leg_capped`, and pass `max_distance_m` as the cap to `_leg_capped_distances`.
  - Update the docstrings that mention 1,500 m or the 500 m cap.
- [ ] **Step 4: Run the tests.** Run them, plus `.venv/bin/pytest tests/unit -q -k "leg_cap or accessibility_core or indicator_config"`. Expected: PASS.
- [ ] **Step 5: Expose the setting in the Settings UI** in the access section, as a number input with min 500, max 3000, step 100. Follow the existing `AccessScoresConfig` form (schema-driven, per `project_config_schema_forms`), and add the label and help copy to the messages. Run `npx vitest run src/lib/settings`.
- [ ] **Step 6: Commit:** `feat(access): one project search limit (2 km); the legacy leg cap follows it`.

### Task 4: Squares are the mean of their sample points under every method

**Files:**
- Modify: `src/ghsci/indicators/builtins/grid_accessibility.py`, `src/ghsci/indicators/methodology.py`.
- Delete:
  - `_score_rows`, `_score_cells_from_origins`, `_derive_street_origins`;
  - the representative branch of `grid_access_pt_any`;
  - the field `grid_access_from_sample_points` and its reader at `grid_accessibility.py:485`.

  `_prepare_grid_routing`, `_derive_grid_origins` and `_GridRoutingContext` stay until Task 6: the `grid_distance_*` producers still use them, and the views read those producers until Task 5. Grep each helper's readers before deleting it.
- Test: `tests/unit/test_grid_access_from_sample_points.py` (rename to `test_grid_access_scores.py`), `tests/unit/test_grid_accessibility.py`.

**Interfaces:**
- **Produces:** `_accessibility_kernel(ctx, inputs, params, dest)` always yields `_sample_point_rows(...)`. A square's value is `mean(score_array(d, params)[points in square]) * 100`, and squares without points get no row.

- [ ] **Step 1: Write the failing tests**, parametrised over `["legacy_v0", "legacy_v4_16"]`:

```python
def test_square_is_mean_of_its_sample_points(methodology):
    # 2 squares; square A holds points at 100 m and 900 m, square B holds one at 300 m; threshold 500
    rows = run_grid_score(methodology, points={"A": [100, 900], "B": [300]})
    assert rows == {"A": 50.0, "B": 100.0}

def test_square_without_sample_point_has_no_value(methodology):
    rows = run_grid_score(methodology, points={"A": [100]}, squares=["A", "C"])
    assert "C" not in rows
```

  `run_grid_score` is a small helper in the test file over the existing synthetic network fixtures. Reuse whatever `test_grid_access_from_sample_points.py` builds today.
- [ ] **Step 2:** Run them. Expected: `legacy_v0` cases FAIL.
- [ ] **Step 3: Implement.** Delete the field and the representative path, and make `_sample_point_rows` the only kernel body. Then rewrite the existing grid tests that assert representative-point values. A test that only protected the representative path gets deleted.
- [ ] **Step 4:** Run `.venv/bin/pytest tests/unit -q -k "grid_access or grid_accessibility or methodology"` and `.venv/bin/mypy --strict src/ghsci`. Expected: PASS.
- [ ] **Step 5: Commit:** `refactor(access): every methodology scores a square as the mean of its sample points`.

### Task 5: Views score sample-point distances at T; the mixed-support gate goes

**Files:**
- Modify:
  - `src/ghsci/indicators/access_views.py`;
  - `src/ghsci/indicators/metrics.py` (delete `mixed_support`);
  - `src/ghsci/api/city_summary.py` and `src/ghsci/indicators/_metric_labels.py` (delete the readers of `mixed_support` and the basis note);
  - `src/ghsci/api/routes/access.py` (drop the `views_available` branch and the `reason`/`views_available` response fields; Task 7 adds `raster_key`).
- Test: `tests/unit/test_access_views.py`.

**Interfaces:**
- **Consumes:** stored `sp_distance_<key>_m` results (one per sample point), the sample point → square assignment used by `_sample_point_rows` (`_covering_cell_index`, first covering cell), and the square population weights.
- **Produces:**
  - `cell_values(view, sources, point_distances, point_cells, *, published=False) -> dict[FeatureId, float | None]`. Each square's mean of `score_array(d, view.score_params())` × 100 over its points; `pt_any` takes `element_wise_max` of its two sources' scores per point, as its kernel does. It replaces the `nearest` mapping argument.
  - `region_view(...)`, `area_view(...)` and `published_view(...)` keep their signatures.
  - `search_horizon(backend, key, *, network_mode) -> float` reads `accessibility_distance_m` from the `sp_distance_<source>_m` result sets' `parameters_json`. That is also the leg cap under `legacy_v4_16`.
  - **Deleted:** `views_available`, `VIEWS_UNAVAILABLE_KEY`, `VIEWS_UNAVAILABLE_REASON` and `metrics.mixed_support`.

- [ ] **Step 1: Write the failing tests**, parametrised over both methodologies:

```python
def test_published_view_reproduces_stored_figure(methodology):
    backend = computed_fixture_project(methodology)          # existing fixture, now both methods
    for key in ("bar", "pt_any", "public_open_space_any"):
        assert region_view(backend, key, published_view(backend, key, network_mode=MODE),
                           network_mode=MODE, published=True) == stored_region_values(backend, key)

def test_view_moves_with_threshold(methodology):
    backend = computed_fixture_project(methodology)
    low = region_view(backend, "bar", view(threshold_m=300), network_mode=MODE)
    high = region_view(backend, "bar", view(threshold_m=1500), network_mode=MODE)
    assert all(high[g] >= low[g] for g in low)

def test_view_absent_category_follows_methodology(methodology): ...
    # a destination with no features: legacy_v4_16 → every square None; legacy_v0 → 0.0

def test_view_pt_any_takes_nearer_source(methodology): ...
    # a point 400 m from an OSM stop and 700 m from a GTFS stop scores 1 at T=500
```

- [ ] **Step 2:** Run `.venv/bin/pytest tests/unit/test_access_views.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Read the per-point distances and the square assignment once per data preparation, through the existing `RunScopedInputCache` (`_inputs` lru in `api/routes/access.py`).
  - Score with `score_array`, then average per square with `np.bincount`.
  - Feed the square values to the existing population and area kernels unchanged.
  - Delete the gate and its readers.
- [ ] **Step 4:** Run `.venv/bin/pytest tests/unit/test_access_views.py tests/unit -q -k "city_summary or metric_labels or access"`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat(access): views read sample-point distances under every methodology`.

### Task 6: Delete `grid_distance_<key>_m`, its readers and the last representative-point helpers

**Files:**
- Modify:
  - `src/ghsci/indicators/builtins/grid_accessibility.py` (`_build_distance`, `_distance_kernel`, `_distance_rows`, `grid_distance_pt_any`, the second `register_from_table`, then `_prepare_grid_routing`, `_derive_grid_origins`, `_GridRoutingContext`);
  - `src/ghsci/indicators/builtins/destinations.py` (`grid_distance_slug`);
  - `src/ghsci/indicators/builtins/_params.py` (`GridDistanceParams`);
  - `src/ghsci/indicators/config.py` (the score↔distance pairing);
  - `src/ghsci/api/legacy_export.py`.
- Frontend:
  - `svelte/src/lib/choropleth/fixedScales.ts` (the `m` scale);
  - `svelte/src/lib/map/valueRaster.ts` (`thresholdStops`);
  - the analysis page readers.
- Tests: delete the ones that only cover the distance producer.

- [ ] **Step 1: Write a failing test** in `tests/unit/test_indicator_registry.py`:

```python
def test_no_grid_distance_slugs():
    assert not [s for s in indicator_registry.slugs() if s.startswith("grid_distance_")]
```

- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3: Delete everything listed.** Then run `grep -rn "grid_distance" src svelte/src tests docs/architecture`. It must return nothing outside CHANGELOG/ADR history. `legacy_export` keeps exporting what legacy exports: sample-point distances and square scores.
- [ ] **Step 4:** Run `.venv/bin/pytest tests/unit -q -k "registry or legacy_export or grid_access"`, `npx vitest run src/lib/choropleth src/lib/map` and `.venv/bin/mypy --strict src/ghsci`. Expected: PASS.
- [ ] **Step 5: Commit:** `refactor(access): drop the per-square representative-point distance`.

### Task 7: The access view route, and the square-map raster at T

**Files:**
- Modify:
  - `src/ghsci/api/routes/access.py`: response without `views_available`/`reason`, plus `raster_key`;
  - `src/ghsci/orchestration/rasters.py`: a view raster written on demand, reusing `GridLayers`' lattice writer (the one `GridLayers.put_result` uses);
  - `src/ghsci/api/routes/rasters.py`, if the key pattern needs to admit view keys.
- Test: `tests/unit/test_access_route.py` (or the existing route test), `tests/unit/test_view_raster.py`.

**Interfaces:**
- **Produces:**
  - `GET /api/v1/projects/{id}/access/{key}/view?threshold_m=T[&area_file=…]` returns `AccessViewResponse{key, unit, published, exploratory, horizon_m, area_files, groups, raster_key}`. `raster_key: str | None` is the key of the square raster at T, served by the existing `/rasters/{key}/tilejson` and tiles routes. It is `None` for an `area_file` view.
  - `view_raster_key(project_backend, artifact_root, key: str, view: AccessView) -> str` writes `rasters/views/<sha256(result digest, key, view)>.tif` (+ record) if absent, and returns its key. Keep the newest 64 view rasters per project and delete older ones when writing. Rule `"nearest"`, scope as the grid's.
  - `threshold_m` is validated as a multiple of 50 and ≤ `horizon_m`; otherwise 422.

- [ ] **Step 1: Write the failing tests.**

```python
def test_view_threshold_beyond_limit_is_422(client, computed_project): ...
    # threshold_m = horizon_m + 50 → 422
def test_view_threshold_off_step_is_422(client, computed_project): ...   # 525 → 422
def test_view_raster_matches_cell_values(computed_project):
    key = view_raster_key(backend, root, "bar", view(threshold_m=800))
    assert raster_cell_values(root, key) == pytest.approx(cell_values_at(backend, "bar", 800), abs=1e-6)
def test_view_raster_is_reused_and_pruned(computed_project): ...
    # same T twice → same key, one file; 65 distinct T → 64 files remain
```

- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement as in Interfaces. Regenerate the frontend API schema (`svelte/src/lib/api/schema.d.ts`).
- [ ] **Step 4:** Run the four tests plus `.venv/bin/pytest tests/unit -q -k "access or raster"`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat(access): serve the square map at any threshold as a value raster`.

### Task 8: `MapRangeControl` component

**Files:**
- Create: `svelte/src/lib/components/map/MapRangeControl.svelte`, `MapRangeControl.svelte.test.ts`.

**Interfaces:**
- **Produces:**

```ts
type Props = {
  value: number;                          // metres, bindable
  min: number; max: number; step: number; // 100, horizon_m, 50
  stops: number[];                        // snap dots, metres: [400, 800, 1200, 1600, 2000]
  format: (v: number) => string;          // e.g. "600 m · 8 min" (caller's)
  readout: string | null;                 // "26.5 %"; null while loading
  explanation: string | null;             // the one sentence (caller-formatted, may contain <b>)
  onCommit: (v: number) => void;          // fired after debounce / on release
  ariaLabel: string;
}
```

- **Layout:**
  - one row, `h-10`, rounded-full, `bg-card` with a border and shadow (as the existing map pills);
  - on desktop, floating at the top centre, `w-[26rem]`;
  - on a phone (`max-sm`), full width under the top bar, inset 8 px.
- **Slider:** the shadcn `Slider` with stop dots drawn on the track. The readout has a dotted underline.
- **Explanation:** bits-ui `Popover`. It opens on `pointerenter` when `pointerType === 'mouse'`, closes on `pointerleave` unless pinned, and pins on click or tap. Outside click closes.

- [ ] **Step 1: Write the failing tests** (vitest + @testing-library/svelte):

```ts
it('snaps to a stop released within 80 m', ...)          // release at 830 → value 800
it('does not snap farther than 80 m', ...)                 // release at 900 → 900
it('max equals the max prop', ...)                         // slider aria-valuemax === max
it('commits once per drag after the debounce', ...)        // fake timers, 5 inputs → 1 onCommit
it('opens the explanation on mouse hover and on tap', ...) // pointerenter mouse → visible; click → stays
it('shows no label, icon or marker besides value and readout', ...)
```

- [ ] **Step 2:** Run `npx vitest run src/lib/components/map/MapRangeControl`. Expected: FAIL.
- [ ] **Step 3:** Implement it. The debounce is 150 ms while dragging, plus an immediate commit on release. The snap runs on release only.
- [ ] **Step 4:** Run the tests again, plus `npm run lint`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat(ui): MapRangeControl, a one-row map control for a distance`.

### Task 9: Wire the control, the map and the legend on the Analysis page

**Files:**
- Modify:
  - `svelte/src/routes/projects/[project_id]/analysis/+page.svelte`;
  - `svelte/src/lib/components/layers/GraduatedLegendImplementation.svelte` (drop the `threshold` prop and the class table for access);
  - `svelte/messages/{en,es,es.review}.json`.
- Delete: `svelte/src/lib/components/analysis/AccessExplore.svelte` and its test. The control replaces it.
- Create: `svelte/src/lib/analysis/accessThreshold.svelte.ts`, holding per-project exploration state in localStorage (key `ghsci:access-threshold:{projectId}:{key}`) with request sequencing.

**Interfaces:**
- **Consumes:** Task 7's view route (`raster_key`, `horizon_m`, `groups`, `published.threshold_m`) and Task 8's `MapRangeControl`.
- **Produces:** `accessThreshold(projectId, key)` returns `{ value, set(v), view /* latest response for the latest T only */ }`.

- [ ] **Step 1: Write the failing tests.**

```ts
// accessThreshold.test.ts
it('starts at the published threshold and remembers per project', ...)
it('ignores a stale response', ...)   // resolve T=800 after T=1200 → view stays 1200's
// +page analysis test
it('paints the square map from the view raster_key at the chosen threshold', ...)
it('legend reads "People within 800 m of a bar" with a 0–100 % bar and nothing else', ...)
it('area files follow the threshold', ...)   // area unit → groups from view?area_file=…&threshold_m=800
```

- [ ] **Step 2:** Run `npx vitest run src/lib/analysis src/routes/projects`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Mount `MapRangeControl` while an access metric is painted.
  - `format = v => \`${v} m · ${Math.round(v / 80)} min\``.
  - `readout` is the whole-city group's value, formatted `x.x %`.
  - `explanation` is the en copy from Global Constraints.
  - Paint the square layer from `raster_key` with the existing `pct` 0–100 scale used by `pct_access_500m_*`.
  - Delete `AccessExplore` and the `accessThreshold`/`thresholdApplied` state on the page.
- [ ] **Step 4:** Run the tests, plus `npm run check && npm run lint`. Expected: PASS (only the 4 known preference errors).
- [ ] **Step 5: Commit:** `feat(analysis): explore access at any threshold from one compact control`.

### Task 10: Verify on the reference run and Las Palmas; full suite

**Files:** none, unless a bug is found. Record the results in the PR body.

- [ ] **Step 1: Rebuild and start the branch server** with the cost-gate data dir (`/private/tmp/claude-501/s/011131706792/scratchpad/costgate/branch`). Recompute both projects (`POST /projects/{id}/workflow-runs {"scope":"required","target_phase":"indicator_computation"}`): the reference run `b0e2aa68-…` and Las Palmas `6640ee6d-…`.
- [ ] **Step 2: Record:**
  - the city `pct_access_500m_*` before and after on the reference run (the expected change is the 2-junction boundary effect only);
  - the populated squares with no value, per category, on both projects;
  - the leg-cap search time at 2 km against the old 500 m cap (from the indicator task timings).
- [ ] **Step 3: Investigate the 7 squares** that stayed empty without the cap (near (-15.45, 28.118) and (-15.414, 28.156)). Fix them only if the cause is a defect, with a regression test.
- [ ] **Step 4: Check in the browser pane on desktop and phone (375×812).** Drag the control, watch the map and the % move, and hover or tap the % for the explanation. Take screenshots.
- [ ] **Step 5: Run the full suites:** `make test-fast`, `make lint`, `make type-check`, and `cd svelte && npm run check && npm run lint && npx vitest run`. Expected: green. Note any pre-existing failure, and check it on `main` first.
