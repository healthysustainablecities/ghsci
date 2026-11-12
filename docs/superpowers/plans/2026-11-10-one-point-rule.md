# One Point Rule, Pixel Green Cover, Measured Additivity — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every point count follows one rule (a point counts once unless areas overlap; a boundary tie is a fixed-seed draw), sample-point averages keep a boundary point in every area it touches, area green cover is measured on the pixels like the city's, and "areas add up to the city" is read from the results.

**Architecture:** One tie-break in `_spatial_ops.one_owner`, seeded on the point's coordinates, candidates ordered by geometry, never by id. Counts use `point_owners`; sample-point averages use `covers`. The city counts intersections with `covers` (a single polygon: the same rule). The loader framework gains optional upstreams (the spec format already names them); `GreennessLoader` declares `custom_areas` optional and measures each area as one more zonal target, exactly as it measures open spaces, cells and the region. `adds_up_to_region` compares Σ `area_population` with `region_population`. Legacy GHSCI 4.16's city and grid figures keep their own predicates.

**Tech Stack:** Python 3, shapely 2, numpy, hashlib, exactextract, rasterio, DuckDB + Postgres, pytest, Svelte (generated API types).

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md` (amended by Task 7). Measurement behind the rule (Las Palmas 2025, 13 OSM admin-level-9 barrios): exactly on a shared edge — 0/4,331 intersections, 1/2,544 destinations, 135/32,510 sample points (up to 18% of Fincas Unidas' sample points). Script: `/tmp/claude-0/-workspace-ghsci/ab8342ed-8f9c-5b8e-abec-0a6862286801/scratchpad/ties/measure.py`.

## Global Constraints

- `legacy_v4_16` city and grid figures stay bit-for-bit: region intersections `touching_cells`, grid intersection counts `cell_intersection_counts` (`contains`), grid destination counts `intersects`. Existing legacy parity tests pass untouched.
- Custom-area point figures follow this plan under every methodology. Custom-area population shares keep ADR 0020's planar rule under `"whole"` (legacy GHSCI's own `area_weighted` aggregation) and the stored shares under `"share"`.
- The tie-break never reads feature ids or input order: the same file re-uploaded, or with its rows reordered, gives the same counts. Seed: the bytes `b"ghsci/adr-0021/point-tie"`.
- Out of scope, unchanged: the sample-point → grid-cell assignment in `grid_accessibility.py` (`covered_by`, lowest cell index; it also feeds legacy-parity figures); the walkability neighbourhood intersection density (`accessibility.py:1382`, `cell_intersection_counts`, legacy `ST_Contains`). Under the GHSCI method `grid_intersection_count` (one owner) and `local_nh_intersection_density` (contains) therefore treat an intersection exactly on a cell edge differently; Task 7 records it.
- Remove what this plan makes dead (functions, branches, attributes, constants, parameters, tests of removed behaviour); add nothing this plan does not require.
- No attribution lines in commits or PRs. `uv run pytest`; Postgres: `GHSCI_TEST_POSTGRES_DSN=postgresql://postgres@localhost:55432/ghsci_test`. Regenerate `tests/unit/rollup_catalog_baseline.json` with `uv run python tests/unit/test_rollup_catalog_snapshot.py` whenever an indicator description or spec changes.

## Review Focus

1. Overlapping areas: a point in both interiors counts in both (Task 1 `test_point_owners_counts_overlap_in_both`).
2. Reordered or re-uploaded area file: identical counts (Task 1 `test_tie_break_ignores_ids_and_order`).
3. `adds_up_to_region` before indicators have run: False, no error (Task 4).
4. A bad area file: the city's green space still runs (Task 5 `test_failed_optional_upstream_does_not_block`).
5. A project without custom areas: green space unchanged (Task 6 `test_greenness_without_custom_areas_is_unchanged`).

---

### Task 1: One tie-break, independent of ids

**Files:**
- Modify: `src/ghsci/indicators/builtins/_spatial_ops.py:135-179` (`one_owner`, `point_owners`; docstrings)
- Test: `tests/unit/test_point_owners.py` (new); delete `test_point_on_shared_edge_counted_once` in `tests/unit/test_custom_area_kernels.py:~357` (asserted lowest id); rewrite its namesake in `tests/unit/test_city_profile_destinations.py:~55` to assert "exactly one of the two cells"

**Interfaces:**
- Produces: `one_owner(points_xy: np.ndarray, polygons: np.ndarray) -> np.ndarray[int64]` — per point, the index of the polygon it is assigned to, or -1 if none covers it. Exactly one covering polygon → that one. k ≥ 2 covering polygons (a tie) → candidates sorted by `(blake2b(wkb, digest_size=8).digest(), wkb)` where `wkb = shapely.to_wkb(polygon)`; pick candidate `int.from_bytes(blake2b(np.asarray([x + 0.0, y + 0.0], "<f8").tobytes(), key=SEED, digest_size=8).digest(), "little") % k`. Hash only polygons that take part in a tie. Identical polygons (equal WKB) are interchangeable; the order between them is arbitrary.
- Produces: `point_owners(points_xy: np.ndarray, polygons: np.ndarray) -> np.ndarray[intp]` — `(n, 2)` pairs `(point index, polygon index)` sorted by point then polygon: every polygon whose interior contains the point, else its `one_owner` polygon.
- `owner_ids` is removed from both.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_point_owners.py` (`pytestmark = pytest.mark.unit`):
  - `test_tie_break_ignores_ids_and_order`: squares a=box(0,0,1,1), b=box(1,0,2,1); 200 points (1, y) for y in linspace(0.001, 0.999, 200); the assignment as geometries is the same for `[a, b]` and `[b, a]`.
  - `test_tie_break_is_balanced`: those points: each square receives between 70 and 130.
  - `test_tie_break_is_reproducible`: two calls return equal arrays.
  - `test_interior_point_has_one_owner`: (0.5, 0.5) → index of a; (5, 5) → -1.
  - `test_point_owners_counts_overlap_in_both`: box(0,0,2,2) and box(1,1,3,3), point (1.5, 1.5) → two pairs.
  - `test_corner_of_four_goes_to_one`: four unit squares meeting at (1, 1) → exactly one pair for (1, 1).
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_point_owners.py -v` — Expected: FAIL (`owner_ids` still required).
- [ ] **Step 3: Implement**; update every caller (`grep -rn "one_owner(\|point_owners(" src tests`) to the new signatures.
- [ ] **Step 4: Run** `uv run pytest tests/unit -k "owner or custom_area or destination" -q` — Expected: PASS.
- [ ] **Step 5: Commit** `refactor(indicators): a boundary tie is a seeded draw, not the lowest id (ADR 0021)`.

### Task 2: Every point measure uses the rule

**Files:**
- Modify `src/ghsci/indicators/builtins/custom_areas.py`: delete `_area_point_pairs` and its methodology branch; `_points_in_areas` uses `covers` under every methodology and its `_once` key becomes `"custom_area_points"`; `_dest_count_kernel` and `compute_area_intersection_count` use `point_owners`; update the module docstring (~26-29), `_build_dest_count` description (~535-539), `area_intersection_count` description (~732-735), `_points_in_areas` docstring, `area_sample_point_count` description to: "Sample points in the area or on its edge; a point on an edge two areas share is in both, so the areas' counts may sum to more than the city's."
- Modify `src/ghsci/indicators/builtins/city_profile.py`: `_grid_intersections` (~433-460) uses `one_owner` under `"share"`, `cell_intersection_counts` under `"whole"`; `_region_intersections` (~464-515) under `region_intersections == "inside"` counts with `covers` (`count_in_polygon(..., predicate="covers")`), `touching_cells` unchanged; `_grid_destinations` (~591-610) docstring for the new tie-break; remove the Ruling-17 paragraph.
- Modify `src/ghsci/indicators/builtins/_spatial_ops.py`: remove `"contains"` from the `Predicate` Literal (~31) and from `count_in_polygon` (~192) (no caller left); adjust `tests/unit/test_indicator_families.py:~234`.
- Modify the indicator descriptions in `city_profile.py`: `grid_intersection_count` (~714-717) "…in each grid cell, one on a cell edge counted in one cell (legacy GHSCI 4.16: inside only, `ST_Contains`)"; `intersection_count` (~723-727) "…within the unbuffered analysis region, its boundary included…".
- Tests to change: `tests/unit/test_indicator_covariates.py:~528` (`test_intersection_count_excludes_intersections_on_the_region_boundary` → becomes two cases: legacy_v0 counts it, legacy_v4_16 unchanged); `tests/unit/test_grid_legacy_columns.py:~148-164` (edge intersection: one cell under legacy_v0, none under legacy_v4_16); `tests/unit/test_custom_area_kernels.py` `:~370` (sample point on a shared edge is in both), delete `:~449, ~481, ~495` (`test_under_whole_*`) and `:~464` (`test_the_two_rules_do_not_share_a_cache_entry`); `tests/integration/test_custom_areas_add_up.py` (remove the `extra` logic at ~522-532 and `City.destination_extra_owners`; add `intersection_count` and `area_intersection_count` to `SLUGS`); `tests/integration/test_destination_summaries_worker.py` (tie now a seeded draw: assert exactly one cell holds the count under legacy_v0).

**Interfaces:**
- Consumes: Task 1.

  | Figure | `"share"` | `"whole"` |
  |---|---|---|
  | area destination / intersection counts | `point_owners` | `point_owners` |
  | area sample-point averages and count | `covers` | `covers` |
  | grid destination counts | `one_owner` | `intersects` (unchanged) |
  | grid intersection counts | `one_owner` | `cell_intersection_counts` (unchanged) |
  | region intersection count | `covers` | `touching_cells` (unchanged) |
  | region destination / sample-point counts | unchanged (`intersects` ≡ `covers` for points) | unchanged |

- [ ] **Step 1: Write the failing tests:** `test_sample_point_on_shared_edge_is_in_both_averages`; `test_area_counts_ignore_methodology` (an intersection on a shared area edge: total 1 under legacy_v0 and legacy_v4_16); `test_intersection_on_cell_edge_counted_once` (legacy_v0: Σ cells 1; legacy_v4_16: 0 as today); `test_region_counts_an_intersection_on_its_boundary` (legacy_v0: 1); in the integration test build the fixture so at least one network intersection lies exactly on the region boundary and one on a shared area edge (place street nodes there; tolerance as the fixture uses), assert that in the fixture-reach test, and assert Σ `area_intersection_count` == `intersection_count` under legacy_v0 and Σ area destination counts == region destination counts under both methodologies.
- [ ] **Step 2: Run** them — Expected: FAIL.
- [ ] **Step 3: Implement** per the table and the Files list; regenerate the rollup baseline.
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and both integration files on DuckDB and Postgres — Expected: PASS.
- [ ] **Step 5: Commit** `feat(indicators): one point rule for cells, areas and the city (ADR 0021)`.

### Task 3: Custom areas always carry the population shares

**Files:**
- Modify `src/ghsci/loaders/builtins/custom_areas.py`: `CustomAreasLoaderParams.population: dict[str, Any]` required; remove every `population is None` branch (`source_fingerprint`, `key_params`, `resolve_runtime_params`, `derive`).
- Modify `src/ghsci/indicators/builtins/custom_areas.py`: under `"share"` an area without stored shares raises `ValueError(f"custom area {area.id} has no stored cell shares; re-run the custom areas loader")`; remove the per-area planar fallback and the lineage switch for it (planar remains only under `"whole"`).
- Tests: `tests/unit/test_custom_area_kernels.py` — tests that build `_feature(box)` without stored shares and run under the default `"share"` (≈ lines 91-249; the green-cover tests at ~525-575 are replaced in Task 6, leave them) either run under a `"whole"` context (when they test the planar arithmetic) or attach shares with the existing `_stored(...)` helper (when they test the share path); delete `test_missing_stored_shares_fall_back_to_planar`. `tests/unit/test_custom_areas_loader.py` fixtures pass population params (the synthetic raster fixture already there). `tests/contract/test_custom_areas_contract.py:~347` derives areas with a population raster and a `raster_grid` upstream (reuse the loader test's synthetic raster), or stamps `cell_people_shares`/`cell_area_shares` on the seeded areas.

**Interfaces:** `CustomAreasLoaderParams.population: dict[str, Any]` (required; the resolver always passes it — `apply_resolution.py:~772`; a project cannot apply without a population raster — `source_canonicalization.py:~375`).

- [ ] **Step 1: Write the failing tests:** `test_population_is_required`; `test_share_rule_requires_stored_shares` (message contains the area id).
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** and update the fixtures as listed.
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and `tests/contract/test_custom_areas_contract.py` on both backends — Expected: PASS.
- [ ] **Step 5: Commit** `refactor(custom-areas): population shares are always there (ADR 0021)`.

### Task 4: "Areas add up" is read from the results

**Files:**
- Modify `src/ghsci/api/area_summary.py`: `area_summary(items, values_for, rows, *, region_population: float | None)`; remove the `methodology` kwarg, the `resolve_methodology` import and the `CELL_PEOPLE_SHARES_ATTRIBUTE` / `FILE_COVERS_REGION_ATTRIBUTE` checks. `ADDS_UP_RELATIVE_TOLERANCE = 1e-6`. `adds_up_to_region` = rows non-empty and every area's figures (`figures[row.id]`) carry a finite `area_population` and `region_population` is a positive finite number and `abs(Σ area_population − region_population) <= ADDS_UP_RELATIVE_TOLERANCE * region_population`. Rewrite both the function docstring and the `AreaSummaryResponse.adds_up_to_region` field docstring (~55-62) as that one sentence.
- Modify `src/ghsci/api/routes/indicators.py:~99-125`: pass `region_population` = the `region_population` item's value at the feature in `reporting_scope_feature_ids(backend, "region")`, read as `city_figures` reads it (`src/ghsci/api/city_summary.py:~60-78`); None when the item is missing, not computed, or has no value in scope.
- Modify `src/ghsci/loaders/builtins/custom_areas.py`: delete `FILE_COVERS_REGION_ATTRIBUTE`, its computation and its `details_json` entry (~393).
- Regenerate `openapi.json` and `svelte/src/lib/api/schema.d.ts` with `make dump-openapi generate-api`.
- Tests: `tests/unit/test_area_summary.py`, `tests/unit/test_custom_areas_loader.py` (~95, ~164-181: remove the coverage-attribute tests), `tests/integration/test_custom_areas_add_up.py` (~451: new signature).

- [ ] **Step 1: Write the failing tests** in `test_area_summary.py`: areas summing to region × (1 + 1e-7) → True; to region × 0.999 → False; `region_population=None` → False; no rows → False; an area without `area_population` → False; overlapping areas summing above the region → False.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_area_summary.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement**; regenerate the API files.
- [ ] **Step 4: Run** `tests/unit/test_area_summary.py`, `tests/unit/test_custom_areas_loader.py`, the route tests (`grep -rln "area-summary" tests`), and `tests/integration/test_custom_areas_add_up.py` on both backends — Expected: PASS (legacy_v4_16 False, legacy_v0 True, from the data).
- [ ] **Step 5: Commit** `feat(api): areas add up when their people do (ADR 0021)`.

### Task 5: Loaders can declare optional upstreams

The loader spec format already has an "Optional upstreams" line (every `docs/architecture/specs/loaders/*.md`, always "none"); the code has no such concept. This task makes it real, once, for every loader.

**Files:**
- Modify `src/ghsci/loaders/decorator.py` (~60-80, ~200-240): `LoaderSpec.optional_upstream_loaders: list[str] = []`; `@source_loader(optional_upstream_loaders=...)`; validation: disjoint from `upstream_loaders`, no self-reference.
- Modify `src/ghsci/loaders/dag.py`: add `upstream_roles(spec: LoaderSpec, present: Container[str]) -> list[str]` = `spec.upstream_loaders` + the optional roles that are in `present`, in declaration order — the one place the rule lives. `topological_order` never resolves an optional role from the registry and adds an edge only when that role is selected.
- Make every reader that follows upstreams call `upstream_roles` (no other copy of the rule): `loaders/runner.py:~468, ~832, ~1370` (`present = results`); `orchestration/dag.py:~159` (`present = tid_by_role`); `orchestration/orchestrator.py:~989` (`present` = planned roles; a loader whose optional upstream failed fetches inline, no new plumbing); `assets/graph.py:~87` (`present = loader_specs`). `orchestrator.py:~575` stays as it is (`spec.upstream_loaders`, required only): an optional upstream that failed is absent from `results`, so its dependant runs without it. Resume: a resumed dependant whose optional upstream was not resumed still goes through the runner; its task row is not rewritten. Export `upstream_roles` from `src/ghsci/loaders/__init__.py` next to `topological_order`. Update the module docstrings that describe upstreams (`loaders/__init__.py:~13`, `loaders/dag.py:~4,~33,~45`, `assets/graph.py:~12`, `orchestrator.py:~24`) and the "Loader contract" text in `docs/architecture/05_DATA_PIPELINE.md` (~11, ~21, ~453).
- Modify `tests/unit/test_loader_spec_parity.py:~95` (project `optional_upstream_loaders`) and add `optional_upstream_loaders: []` to the front matter of every `docs/architecture/specs/loaders/*.md` and `docs/architecture/specs/SPEC_TEMPLATE.md` (the parity test requires every code fact in every spec, ~138-143).
- Tests: `tests/unit/test_loader_optional_upstreams.py` (new).

**Interfaces:**
- Produces: `LoaderSpec.optional_upstream_loaders`; `upstream_roles(spec, present) -> list[str]` in `ghsci.loaders.dag`.

- [ ] **Step 1: Write the failing tests** with two toy loaders `a` and `b` (`b` declares `optional_upstream_loaders=["a"]`): `test_optional_upstream_absent` (`topological_order([b], registry)` → `[b]`, `a` not pulled from the registry; the runner calls `b.derive` with `upstreams` lacking `"a"`); `test_optional_upstream_present_orders_and_passes` (`[a, b]` → a before b; `upstreams["a"]` is a's result; b's reuse key changes when a's output changes); `test_failed_optional_upstream_does_not_block` (orchestrator: a fails, b still runs without it); `test_optional_and_required_must_be_disjoint` (decorator raises); `test_asset_graph_edge_only_when_present`; `test_absent_optional_upstream_adds_no_identity_term` (b's upstream identities without `a` equal those of its required roles alone, so a project without the optional source keeps its reuse key).
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_loader_optional_upstreams.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` — Expected: PASS, no existing loader's behaviour changed (none declares an optional upstream yet).
- [ ] **Step 5: Commit** `feat(loaders): optional upstreams, as the loader specs already describe them`.

### Task 6: Green space measures custom areas on the pixels

**Files:**
- Modify `src/ghsci/loaders/builtins/greenness.py`: `optional_upstream_loaders=["custom_areas"]`; the `custom_area` features from `upstreams.get("custom_areas")` join `targets` (~338) and fall into the existing `else` branch (~383), so each gets `green_share` exactly as the region does, under both methods (`_zonal_means` and `legacy_ee.centre_means`) with no new branch; `OBSERVATION_SCOPES`: add `("custom_area", "green_share")`, remove `("grid_cell", "ndvi_valid_share")`; remove the grid-cell `ndvi_valid_share` observation (added only for the cell-based area figure); module docstring outputs. Without a `custom_areas` upstream greenness writes no area observation and retires none: areas that stay current after a failed `custom_areas` keep their last `green_share` (the failed-loader policy; that phase fails, so no indicator reads it), and areas removed from the config are retired with their observations by provisioning (`apply_provisioning.py:~358`).
- Modify `src/ghsci/indicators/builtins/custom_areas.py`: `area_green_cover_pct` = 100 × the area's `green_share` observation, declared like the region's `green_cover_pct` in `green_space.py`; keep `"areas": _AREAS` among its inputs and emit only for current area ids; remove the cell weighting and its inputs; keep `cell_area_km2` in `_spatial_ops.py` (used at `city_profile.py:~142`), drop only its import here.
- Docs: `docs/architecture/specs/loaders/greenness.md`: front matter `optional_upstream_loaders: [custom_areas]`, the "Optional upstreams" line, outputs.
- Tests: `tests/unit/test_greenness_loader.py`, `tests/unit/test_custom_area_kernels.py` (green-cover tests), `tests/contract/test_greenness_loader_contract.py` (count back to 4 without areas at ~164; delete the cell `ndvi_valid_share` assertion and comment at ~162, ~172-175; add a case with a `custom_areas` upstream of two areas: each area has one current `green_share` on both backends, and re-deriving with the areas replaced leaves only the new areas' observations current); `tests/unit/test_catalog_execution_contract.py:~297` (`observation_values_pushdown` 69→68, its comment "+2 (ADR 0021): … `green_share` and `ndvi_valid_share`" (~297-298) replaced by "+1 (ADR 0021): area_green_cover_pct reads the area's green_share"; `feature_spatial_pushdown` (~238) 218→216, its comment "+3 (ADR 0021): the areas, cells and sentinel of `area_green_cover_pct`" replaced by "+1 (ADR 0021): the areas of `area_green_cover_pct`").

**Interfaces:** consumes `optional_upstream_loaders` (Task 5); produces observation `green_share` (fraction) on each `custom_area` feature.

- [ ] **Step 1: Write the failing tests:** `test_greenness_measures_each_custom_area` (synthetic composite; with a `custom_areas` upstream each area's `green_share` equals the zonal function's value for that polygon; both methods); `test_tiling_areas_green_adds_up` (areas tiling the region along pixel edges of a synthetic composite, so every coverage is 0 or 1: Σ areas green_share × valid-pixel count == region green_share × region valid-pixel count within 1e-12, both methods); `test_greenness_without_custom_areas_is_unchanged` (no upstream → the same observations for open spaces, cells and region as before, minus the removed cell `ndvi_valid_share`); `test_area_green_cover_reads_the_area_observation` (100 × green_share, current areas only); `test_failed_custom_areas_keeps_area_green_share`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** (Changing only the area file moves greenness's reuse key through the `custom_areas` identity, so `derive` reruns; the composite's cache key is recipe + grid + scenes, `greenness.py:~271`, so `get_or_build_cached` hits and no imagery is downloaded.)
- [ ] **Step 4: Run** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and the greenness contract file on both backends — Expected: PASS; regenerate the rollup baseline.
- [ ] **Step 5: Commit** `feat(green-space): measure each custom area on the pixels (ADR 0021)`.

### Task 7: The record

**Files:**
- Modify `docs/adr/0021-one-cell-transfer-rule.md`: Decision 2 replaced by Task 2's table and the tie-break (fixed-seed draw on coordinates: unbiased in expectation, integer, independent of ids and order; sample-point averages keep boundary points in every area); the Las Palmas barrio measurement; green cover measured by `GreennessLoader` over each area (optional upstream); `adds_up_to_region` from results (relative 1e-6); the two out-of-scope differences in Global Constraints; remove superseded text (lowest id, Rulings 16/17 behaviour, the coverage tolerance, the planar fallback under `"share"`, cell-based green cover).
- Modify `CHANGELOG.md` (this branch's entry, ~line 13 — rewrite the sentences this plan contradicts: sample points on a shared edge, cell-based green cover, "or the project has no population" — then add): region and grid intersection counts under the GHSCI method now count an intersection on a boundary once; area counts under legacy 4.16 count a shared-edge point once; area green cover from pixels, and green space for areas reruns when the area file changes; `adds_up_to_region` is read from the results.
- Modify `docs/architecture/11_INDICATOR_CATALOG.md` (custom-area section), `docs/architecture/specs/loaders/custom_areas.md`.
- [ ] **Step 1:** Edit; every claim must name the function that implements it.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_loader_spec_parity.py -q` and any docs tests — Expected: PASS.
- [ ] **Step 3: Commit** `docs: one point rule, pixel green cover, measured additivity (ADR 0021)`.
