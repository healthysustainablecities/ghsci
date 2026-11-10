# One Point Rule, Pixel Green Cover, Measured Additivity — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every point measure follows one rule (counted once unless areas overlap; boundary ties broken by a fixed-seed random draw; sample-point averages keep boundary points in every area they touch), area green cover is measured on the pixels like the city's, and "areas add up to the city" is read from the results.

**Architecture:** One tie-break in `_spatial_ops.one_owner` (seeded on the point's coordinates, candidates ordered by geometry, never by id). Counts use `point_owners`; sample-point averages use `covers`. The city counts by the same rule as an area (one polygon → `covers`). `GreennessLoader` gains the optional `custom_areas` upstream and measures each area as it measures the region. `adds_up_to_region` compares Σ `area_population` with `region_population`. Legacy GHSCI 4.16's city and grid figures keep their own predicates.

**Tech Stack:** Python 3, shapely 2, numpy, hashlib, exactextract, DuckDB + Postgres, pytest.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md` (amended by Task 6 of this plan); measurement behind the decisions: Las Palmas, 13 OSM barrios — 0/4,331 intersections, 1/2,544 destinations, 135/32,510 sample points exactly on a shared edge; up to 18% of one barrio's sample points (Fincas Unidas).

## Global Constraints

- `legacy_v4_16` city and grid figures stay bit-for-bit: region intersections `touching_cells`, grid intersection counts `contains` (`cell_intersection_counts`), grid destination counts `intersects`. The existing parity tests keep passing untouched.
- Custom-area figures follow this plan's rule under every methodology (areas are not part of a published legacy series).
- The tie-break never reads feature ids or input order: re-uploading the same file, or reordering its rows, gives the same counts.
- The tie-break seed is the constant `b"ghsci/adr-0021/point-tie"`.
- No attribution lines in commits or PRs. Run tests with `uv run pytest`; Postgres: `GHSCI_TEST_POSTGRES_DSN=postgresql://postgres@localhost:55432/ghsci_test`.
- Out of scope: the sample-point → grid-cell assignment in `grid_accessibility.py` (`covered_by`, lowest cell index) feeds legacy-parity grid figures and stays as it is.
- Remove what this plan makes dead (functions, attributes, constants, tests of removed behaviour); add nothing not required here.

## Review Focus

1. Overlapping areas: a point in both interiors still counts in both (Task 1 test `test_point_inside_two_overlapping_areas_counts_in_both` stays green).
2. Rows of the area file reordered or re-uploaded with new ids: identical counts (Task 1 test `test_tie_break_ignores_ids_and_order`).
3. A project upgraded from before this branch: its areas lack nothing the new code requires after the one re-prepare (Task 3 test `test_population_is_required`; every project re-prepares because loader code changed).
4. `adds_up_to_region` with no `region_population` result yet (indicators not run): False, no error (Task 4 test).
5. A project without custom areas: green space runs exactly as before (Task 5 test `test_greenness_without_custom_areas_is_unchanged`).

---

### Task 1: One tie-break, independent of ids

**Files:**
- Modify: `src/ghsci/indicators/builtins/_spatial_ops.py:135-188` (`one_owner`, `point_owners`)
- Test: `tests/unit/test_point_owners.py` (new; move the existing `one_owner`/`point_owners` unit tests here if they live elsewhere)

**Interfaces:**
- Produces: `one_owner(points_xy: np.ndarray, polygons: np.ndarray) -> np.ndarray` — for each point the index of the one polygon it is assigned to, or -1 when none covers it. A point covered by exactly one polygon gets it; a point covered by k ≥ 2 (a boundary tie) gets candidate `h(point) mod k`, where candidates are ordered by `blake2b(shapely.to_wkb(polygon), digest_size=8)` and `h(point) = int.from_bytes(blake2b(seed + float64 x,y bytes, digest_size=8))`.
- Produces: `point_owners(points_xy: np.ndarray, polygons: np.ndarray) -> np.ndarray` — `(n, 2)` int pairs `(point index, polygon index)`, sorted: every polygon whose interior contains the point, else the `one_owner` polygon.
- The `owner_ids` parameter is removed from both.

- [ ] **Step 1: Write the failing tests:**
  - `test_tie_break_ignores_ids_and_order`: two unit squares sharing x=1, 200 points on the shared edge; `one_owner` on `[a, b]` and on `[b, a]` assigns each point to the same square (compare geometries, not indices).
  - `test_tie_break_is_balanced`: those 200 points split between the squares with each side in [70, 130].
  - `test_tie_break_is_reproducible`: two calls give identical arrays.
  - `test_interior_point_has_one_owner`: (0.5, 0.5) → square a; (5, 5) → -1.
  - `test_point_inside_two_overlapping_areas_counts_in_both`: `point_owners` with two overlapping squares and a point in both interiors → two pairs.
  - `test_corner_of_four_goes_to_one`: four unit squares meeting at (1, 1) → exactly one pair for that point.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_point_owners.py -v` — Expected: FAIL (signature has `owner_ids`; ordering by id).
- [ ] **Step 3: Implement** the two functions in `_spatial_ops.py`; update every caller to the new signatures (grep `one_owner(` and `point_owners(`), passing nothing for ids.
- [ ] **Step 4: Run** `uv run pytest tests/unit -k "owner or custom_area or destination" -q` — Expected: PASS (update tests that asserted "lowest id wins" to assert "exactly one of the candidates", never which).
- [ ] **Step 5: Commit** `refactor(indicators): a boundary tie is a seeded draw, not the lowest id (ADR 0021)`.

### Task 2: Every point measure uses the rule

**Files:**
- Modify: `src/ghsci/indicators/builtins/custom_areas.py` (`_area_point_pairs` removed; `_points_in_areas`; `_dest_count_kernel`; `compute_area_intersection_count`; `area_sample_point_count` description)
- Modify: `src/ghsci/indicators/builtins/city_profile.py` (`_grid_intersections` ~433-460, `_region_intersections` ~464-515, `_grid_destinations` ~595-610; docstrings)
- Test: `tests/unit/test_custom_area_kernels.py`, `tests/unit/test_city_profile_destinations.py`, the region/grid intersection unit tests (grep `intersection_count` under tests/unit), `tests/integration/test_custom_areas_add_up.py`, `tests/integration/test_destination_summaries_worker.py`

**Interfaces:**
- Consumes: `one_owner`, `point_owners` (Task 1).
- Produces: `_points_in_areas(ctx, inputs) -> dict[area id, list[point id]]` using `covers` for every methodology (a boundary sample point is in every area it touches).
- Produces, per methodology:

  | Figure | `"share"` (GHSCI) | `"whole"` (legacy 4.16) |
  |---|---|---|
  | area dest / intersection counts | `point_owners` | `point_owners` |
  | area sample-point averages and count | `covers` | `covers` |
  | grid destination counts | `one_owner` | `intersects` (unchanged) |
  | grid intersection counts | `one_owner` | `cell_intersection_counts` (unchanged) |
  | region intersection count | `covers` (methodology `region_intersections == "inside"`) | `touching_cells` (unchanged) |
  | region destination / sample-point counts | unchanged (`intersects` ≡ `covers` for points) | unchanged |

- [ ] **Step 1: Write the failing tests:**
  - areas: `test_sample_point_on_shared_edge_is_in_both_averages` (both areas' means include it); `test_area_counts_ignore_methodology` (same `area_intersection_count` under legacy_v0 and legacy_v4_16 for an edge point: total 1).
  - grid: `test_intersection_on_cell_edge_counted_once` under legacy_v0 (Σ cells == 1), and the same input under legacy_v4_16 gives today's `contains` result (0).
  - region: `test_region_counts_an_intersection_on_its_boundary` under legacy_v0 (1), under legacy_v4_16 unchanged.
  - integration (`test_custom_areas_add_up.py`): Σ area destination counts == region destination counts under both methodologies (restores equality under legacy, which Ruling 16 had broken); Σ area intersection counts == region intersection count under legacy_v0 only (legacy_v4_16's region counts whole touching cells, so it is not expected to match).
- [ ] **Step 2: Run** them — Expected: FAIL.
- [ ] **Step 3: Implement** per the table; delete `_area_point_pairs` and its methodology branch; `area_sample_point_count` description: "Sample points in the area or on its edge; a point on an edge shared by two areas is in both, so the areas' counts may sum to more than the city's."
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and the two integration files on both backends — Expected: PASS; regenerate `tests/unit/rollup_catalog_baseline.json` (`uv run python tests/unit/test_rollup_catalog_snapshot.py`) if descriptions changed.
- [ ] **Step 5: Commit** `feat(indicators): one point rule for cells, areas and the city (ADR 0021)`.

### Task 3: Custom areas always have the population shares

**Files:**
- Modify: `src/ghsci/loaders/builtins/custom_areas.py` (`CustomAreasLoaderParams.population` required; remove the `population is None` branches in `source_fingerprint`, `key_params`, `resolve_runtime_params`, `derive`)
- Modify: `src/ghsci/indicators/builtins/custom_areas.py` (`_stored_shares` / `_cell_shares`: under `"share"` an area without stored shares raises `ValueError` naming the area; remove the per-area planar fallback and its lineage switch — planar stays only for `"whole"`)
- Test: `tests/unit/test_custom_areas_loader.py`, `tests/unit/test_custom_area_kernels.py`, fixtures that build the loader without population

**Interfaces:**
- Produces: `CustomAreasLoaderParams.population: dict[str, Any]` (required). The resolver already always passes it (a project cannot apply without a population raster: `source_canonicalization.py` raises `UnresolvableConfigError`).

- [ ] **Step 1: Write the failing tests:** `test_population_is_required` (params without `population` fail validation); `test_share_rule_requires_stored_shares` (kernel under legacy_v0 with an area lacking `cell_people_shares` raises `ValueError` mentioning the area name); remove `test_missing_stored_shares_fall_back_to_planar`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement**; update fixtures to pass population params (reuse the synthetic raster fixture the loader tests already have).
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and `tests/contract/test_custom_areas_contract.py` on both backends — Expected: PASS.
- [ ] **Step 5: Commit** `refactor(custom-areas): population shares are always there (ADR 0021)`.

### Task 4: "Areas add up" is read from the results

**Files:**
- Modify: `src/ghsci/api/area_summary.py` (`area_summary` gains `region_population: float | None`; `adds_up_to_region` = rows non-empty and `region_population` known and `region_population > 0` and `abs(Σ area_population − region_population) <= ADDS_UP_RELATIVE_TOLERANCE * region_population`, with `ADDS_UP_RELATIVE_TOLERANCE = 1e-6`; an area without `area_population` makes it False)
- Modify: `src/ghsci/api/routes/indicators.py:99-125` (read the `region_population` value from `listing.items` with `values_for`)
- Modify: `src/ghsci/loaders/builtins/custom_areas.py` (remove `FILE_COVERS_REGION_ATTRIBUTE` and its computation)
- Modify: `openapi.json` (field description; regenerate with the repo's mechanism)
- Test: `tests/unit/test_area_summary.py`

- [ ] **Step 1: Write the failing tests:** tiling figures summing to the region within 1e-7 → True; summing to 99.9% → False; no `region_population` → False; empty rows → False; overlapping areas whose people sum above the region → False (no method or overlap check needed: the data decides).
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_area_summary.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement**; the docstring states the rule in one sentence and drops the list of geometric conditions.
- [ ] **Step 4: Run** the area-summary tests, the route tests (grep `area-summary` in tests), and `tests/integration/test_custom_areas_add_up.py` on both backends — Expected: PASS (legacy_v4_16 → False, legacy_v0 → True, from the data).
- [ ] **Step 5: Commit** `feat(api): areas add up when their people do (ADR 0021)`.

### Task 5: Area green cover measured on the pixels

**Files:**
- Modify: `src/ghsci/loaders/runner.py:1370` (an upstream role absent from `results` is left out, as lines 468 and 832 already do)
- Modify: `src/ghsci/loaders/builtins/greenness.py` (`upstream_loaders` adds `"custom_areas"`; targets include the `custom_area` features when that upstream is present; each gets `green_share`, as the region does, in both the reviewed and the `legacy_ee` paths; declared outputs and docstring updated; the grid-cell `ndvi_valid_share` added for the cell-based figure is removed)
- Modify: `src/ghsci/indicators/builtins/custom_areas.py` (`area_green_cover_pct` = 100 × the area's `green_share` observation, declared like the region's `green_cover_pct` in `green_space.py`; remove `compute_area_green_cover`'s cell weighting and any helper only it used, e.g. `cell_area_km2` if unused elsewhere)
- Modify if needed: the orchestration DAG / asset graph / planner code that assumes every declared upstream role is configured (grep `upstream_loaders` in `src/ghsci/orchestration` and `src/ghsci/assets`); the loader spec docs listing upstreams (spec-parity test)
- Test: `tests/unit/test_greenness_loader.py`, `tests/unit/test_custom_area_kernels.py`, `tests/unit/assets/test_asset_graph.py`, `tests/contract` greenness file (Task 8 of the previous plan changed its count 4→6; restore what the removal implies), a runner/DAG unit test for an absent optional upstream

**Interfaces:**
- Produces: observation `green_share` (fraction) on each `custom_area` feature.

- [ ] **Step 1: Write the failing tests:** `test_greenness_measures_each_custom_area` (synthetic composite: area values equal exactextract coverage-weighted means over each polygon); `test_tiling_areas_green_adds_up` (Σ over areas of valid-pixel-weighted green == region's green × region valid weight within 1e-9, using the loader's own zonal stats); `test_greenness_without_custom_areas_is_unchanged` (no `custom_areas` result → same observations as before); `test_runner_skips_an_absent_upstream_role`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** Confirm the composite cache is reused when only the areas change (reuse key changes through the upstream identity; the composite's cache key does not) and say so in the report.
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and the greenness contract file on both backends — Expected: PASS; regenerate the rollup catalog baseline and the catalog counts/pushdown expectations as earlier tasks did.
- [ ] **Step 5: Commit** `feat(green-space): measure each custom area on the pixels (ADR 0021)`.

### Task 6: The record

**Files:**
- Modify: `docs/adr/0021-one-cell-transfer-rule.md` (Decision 2 table rewritten as Task 2's table; the tie-break and why: unbiased in expectation, integer counts, independent of ids; the Las Palmas barrio measurement; green cover on pixels; `adds_up_to_region` from results; remove superseded text about lowest id, Ruling 16/17 behaviour, coverage tolerance, planar fallback under `"share"`)
- Modify: `CHANGELOG.md` (this branch's entry: what moves — region and grid intersection counts on boundaries under the GHSCI method; area counts under legacy now counted once; area green cover from pixels; green space re-runs when the area file changes)
- Modify: `docs/architecture/11_INDICATOR_CATALOG.md` (custom-area section), `docs/architecture/specs/loaders/custom_areas.md` and the greenness loader spec if present (spec-parity test)
- Test: `uv run pytest tests/unit/test_loader_spec_parity.py -q` and the doc-link tests if any

- [ ] **Step 1:** Edit the documents; every claim must match the code after Tasks 1–5 (cite function names).
- [ ] **Step 2: Run** the spec-parity and docs tests — Expected: PASS.
- [ ] **Step 3: Commit** `docs: one point rule, pixel green cover, measured additivity (ADR 0021)`.
