# Review Round 1 Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 15 findings of the first independent review of branch `design/one-cell-transfer-rule` (23ab83a vs main 4b42909).

**Architecture:** Custom-area point counts follow the file: a file with no overlapping pair of areas counts each point once (`one_owner`), a file with one counts a point in every area it touches; `point_owners` goes. Overlap is judged per pair by the overlap's mean width (> 10 m). Grid point ownership gets its own methodology field. The custom-areas loader stops resolving the population raster itself: it reads the grid's resolved params and raster digest from the grid's run result, measures shares only under the GHSCI method, and measures every area in one exactextract pass shared with the region path.

**Tech Stack:** Python 3, shapely 2, numpy, exactextract, rasterio, DuckDB + Postgres, pytest.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md`, `docs/adr/0020-custom-area-grain.md`. Owner decisions (2026-11-10): (1) custom-area point counts switch on the file — no overlapping pair → counted once with the seeded tie-break; any overlapping pair → in every area that covers the point; (2) the grid point rule gets its own methodology field; (3) a file overlaps when some pair of areas overlaps by an overlap thicker than 10 m on average (mean width = 2 × area ÷ perimeter of the overlap, in metres) — a digitising offset along a shared edge never counts, a nested area does, whatever the areas' sizes; (4) the default `legacy_v0` (and `v1`) count a point on a cell edge once (`one_owner`); (5) the one-time recompute of every loader and indicator this causes is accepted.

## Global Constraints

- `legacy_v4_16` city and grid figures stay bit-for-bit; existing legacy parity tests pass untouched.
- The tie-break and the results of `one_owner` do not change (seed `b"ghsci/adr-0021/point-tie"`, candidates ordered by geometry, never by id or input order).
- Loader params and key schemas change only for `CustomAreasLoader`. Editing `src/ghsci/loaders/*.py` and `_grid_allocation.py` changes code identities, and the new methodology field changes `policy_sha256`, so every loader and indicator recomputes once on the next apply (accepted); consumers still reuse wherever stored rows are identical.
- Remove what the plan makes dead; add nothing it does not require; one implementation per rule.
- No attribution lines. `uv run pytest`; Postgres: `GHSCI_TEST_POSTGRES_DSN=postgresql://postgres@localhost:55432/ghsci_test` (if down: `su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D /var/tmp/ghsci-pg -l /var/tmp/ghsci-pg/log -o '-p 55432 -k /tmp' start"`). Regenerate `tests/unit/rollup_catalog_baseline.json` with `uv run python tests/unit/test_rollup_catalog_snapshot.py` when a spec or description changes.

## Review Focus

1. A file mixing a district and its barrios: every barrio counts the points on its edges (Task 1).
2. A tiling file: counts unchanged and Σ areas == city (existing add-up integration test).
3. With the fetch cache off, the custom-areas loader adds no download (Task 3).
4. A `legacy_v4_16` project with custom areas on a non-pixel grid: the loader stores no shares and never opens the raster (Task 3).
5. A raster whose bytes change while the grid's stored rows stay identical: custom areas recompute (Task 3).

---

### Task 1: Point counts follow the file

**Files:**
- Modify `src/ghsci/loaders/builtins/_custom_area_shares.py`: move `FILE_OVERLAPS_ATTRIBUTE` here (from `loaders/builtins/custom_areas.py:53`); the loader and `src/ghsci/api/area_summary.py` import it from here (keeps the loader out of indicator code identities, as this module's docstring intends).
- Modify `src/ghsci/loaders/builtins/custom_areas.py` (~326): replace `_OVERLAP_TOLERANCE` with `OVERLAP_MIN_WIDTH_M = 10.0`; `file_overlaps` = some pair of clipped areas whose intersection's polygonal parts (`shapely.get_parts` filtered to Polygon/MultiPolygon; a pair with no polygonal part does not overlap), projected to `resolve_metric_crs(region, params.metric_crs)` from `ghsci.roi._geometry`, have area > 0 and mean width `2 × area / shapely.length(polygonal)` (perimeter, holes included) > `OVERLAP_MIN_WIDTH_M` (STRtree over the clipped polygons; pairs that only touch never count). Update the attribute's docstring with the rule and its reason.
- Modify `src/ghsci/indicators/builtins/_spatial_ops.py`: delete `point_owners` (and from `__all__`); add `owned_counts(points_xy, polygons) -> np.ndarray[int64]` = `np.bincount(owner[owner >= 0], minlength=len(polygons))` with `owner = one_owner(points_xy, polygons)`; `one_owner` code unchanged; its docstring (~142) no longer mentions `point_owners`.
- Modify `src/ghsci/indicators/builtins/custom_areas.py`: one helper `_area_point_counts(inputs, points_xy, crs) -> np.ndarray[int64]` — if any area's `attributes_json.get(FILE_OVERLAPS_ATTRIBUTE)` is true (missing reads False), `points_per_polygon(points_xy, polygons, predicate="covers")`, else `owned_counts(points_xy, polygons)`; polygons from `_area_polygons(inputs, crs)`. `_dest_count_kernel` and `compute_area_intersection_count` call it — no other counting code in the module. `_DestCount` drops `noun`, stores `region_slug` (set where the table is built, from the same category key `count_slug` uses) and `output_of` reads it. Descriptions of the area destination and intersection counts: "each point once; a point on an edge two areas share in one of them, by a seeded draw — in a file whose areas overlap, in every area that touches it". Module docstring (~27-32) updated.
- Modify `src/ghsci/indicators/builtins/city_profile.py`: grid destination/intersection kernels use `owned_counts` where they bincount `one_owner` today.
- Tests: `tests/unit/test_point_owners.py` — delete the `point_owners` tests, add `test_owned_counts`, keep every `one_owner` test unchanged; `tests/unit/test_custom_area_kernels.py` — `test_nested_file_counts_edges_in_every_area` (A=box(0,0,2,1), B1=box(0,0,1,1), B2=box(1,0,2,1), all with `file_overlaps` True; points (1,0.5), (0,0.5), (0.5,0.5) → A=3, B1=3, B2=1) and `test_tiling_file_counts_each_point_once` (two tiles, an edge point → total 1); `tests/unit/test_custom_areas_loader.py` — `test_small_nested_area_makes_the_file_overlap` (tiles box(0,0,0.5,1) and box(0.5,0,1,1) plus box(0.1,0.1,0.11,0.11) inside the first — mean width ≈ 556 m → True), `test_edge_offset_does_not_make_the_file_overlap` (box(0,0,0.50001,1) and box(0.5,0,1,1): a ~1 m wide overlap strip → False), delete `test_a_sliver_between_neighbours_is_not_an_overlap` (~160-162; its 0.0001° strip is ~11 m wide), which `test_edge_offset_does_not_make_the_file_overlap` replaces; add `test_overlap_and_touch_in_one_pair` (a pair that overlaps in one place and touches in another → measured on the polygonal part).

**Interfaces:** `owned_counts(points_xy, polygons) -> np.ndarray[int64]`; `_area_point_counts(inputs, points_xy, crs) -> np.ndarray[int64]`; `FILE_OVERLAPS_ATTRIBUTE` in `_custom_area_shares.py`; `OVERLAP_MIN_WIDTH_M` in the loader.

- [ ] **Step 1:** Write the failing tests. **Step 2:** Run `uv run pytest tests/unit/test_point_owners.py tests/unit/test_custom_area_kernels.py tests/unit/test_custom_areas_loader.py -q` — FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto`; `tests/integration/test_custom_areas_add_up.py` and `tests/contract/test_custom_areas_contract.py` on both backends — PASS; regenerate the rollup baseline.
- [ ] **Step 5:** Commit `fix(custom-areas): point counts follow the file; overlap judged per pair`.

### Task 2: Grid point ownership is its own methodology field

**Files:**
- Modify `src/ghsci/indicators/methodology.py`: add `grid_point_ownership: Literal["one_owner", "legacy_predicates"]` to `MethodologyPolicy`, docstring: "How a destination or intersection on the edge two grid cells share is counted: `one_owner` — in one cell, by the seeded draw (ADR 0021); `legacy_predicates` — legacy GHSCI's `ST_Intersects` for destinations (every touching cell) and `ST_Contains` for intersections (neither cell)." Presets: `legacy_v0` and `v1` → `"one_owner"`; `legacy_v4_16` → `"legacy_predicates"`. Update the `legacy_v4_16` "Aligned so far" comment (~600-608). Rewrite the `legacy_v0` module docstring claim (~21-23) that it "reproduces the pre-review pipeline exactly": it does except for the ADR 0021 point and share rules. Rewrite the `population_border_cells` docstring to list exactly what it governs: region population and density, the regional population-weighted means, the custom-area share source (stored shares under `"share"`, planar under `"whole"`), and whether the custom-areas loader stores shares (Task 3).
- Modify `src/ghsci/indicators/builtins/city_profile.py` (`_grid_intersections` ~457, `_grid_destinations` ~609): branch on `methodology_field(ctx, "grid_point_ownership", "one_owner")`.
- Tests: `tests/unit/test_run_identity.py:73-78` (aligned count 25 → 26, 26 → 27), `tests/contract/test_run_identity_contract.py:41` (`_LABEL` 25 → 26), `tests/unit/test_methodology.py:~137` (add `"grid_point_ownership": "legacy_predicates"` to the differences); grid edge tests in `tests/unit/test_grid_legacy_columns.py` and `tests/unit/test_city_profile_destinations.py` select the rule through the new field; new `test_each_preset_sets_grid_point_ownership`.

- [ ] **Step 1:** Write/adjust the tests. **Step 2:** Run — FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and `tests/contract/test_run_identity_contract.py` on both backends — PASS, legacy parity tests untouched.
- [ ] **Step 5:** Commit `refactor(methodology): grid point ownership is its own field`.

### Task 3: The custom-areas loader reads the grid's raster

**Files:**
- Modify `src/ghsci/loaders/result.py`: `LoaderRunResult.params: dict[str, Any] = {}` (the loader's params as resolved in this apply) and `LoaderRunResult.source_content_sha256: str | None = None` (the digest of its source content in this apply, `identity.source_content_sha256`).
- Modify `src/ghsci/loaders/runner.py`: set both at the fresh-result site (~439) and the reused-result site (~1065); `_rehydrate_reused_result` gains a `params` argument passed from `_try_reuse` (and the digest).
- Modify `src/ghsci/loaders/builtins/_grid_allocation.py`: extract `pieces_population(pieces_4326, *, src, params, source_profile) -> list[float]` from `population_shares` (~571-602: transform to the raster CRS, `_decoded_source`, one `exact_extract`, the order assert); `population_shares` calls it for its region pieces (region results unchanged); delete `boundary_shares`; geometry error context "cell inside the boundary".
- Modify `src/ghsci/loaders/builtins/custom_areas.py`: remove `CustomAreasLoaderParams.population`, `key_params` and the population term of `source_fingerprint`; add required `population_border_cells: Literal["share", "whole"]` and `population_sha256: str | None = None`; `resolve_runtime_params` keeps one job — under `"share"` copy `upstreams["raster_grid"].source_content_sha256` into `population_sha256` (no fetch, no hashing; it enters the reuse key as a param); `derive`: under `"whole"` write no share attributes; under `"share"` compute each area's area shares (geodesic, as today), collect every (area, cell) piece with 0 < area share < 1 and cell people > 0 on cells whose `population_share_basis` is `"pixels"`, and only if that list is non-empty open the raster from `RasterGridLoaderParams.model_validate(upstreams["raster_grid"].params).source_path` and call `pieces_population` once; split results back by area; other cells' people share = their area share. Fix the comments that say the region path uses `boundary_shares` (`_custom_area_shares.py:17`, `loaders/builtins/custom_areas.py:8`).
- Modify `src/ghsci/orchestration/resolver/apply_resolution.py`: custom-areas params drop `population`, add `population_border_cells` from the resolved methodology.
- Modify `docs/architecture/specs/loaders/custom_areas.md` front matter and params table (the spec-parity test pins `parameters_fields`).
- Tests:
  - `tests/unit/test_boundary_shares.py` (imports `boundary_shares`, ~15, ~60): port its cases to `pieces_population` (and to the loader's shares where they test areas); delete the `boundary_shares` cases.
  - `tests/unit/test_custom_areas_loader.py`: the `_derive` helper (~43-76) gives the grid stub `params` and `source_content_sha256` instead of injecting `params["population"]`; delete `test_population_is_required` (~253); replace `test_population_raster_changes_the_fingerprint` (~435) with `test_the_grids_raster_digest_changes_the_key`; add `test_custom_areas_reads_the_grids_raster_without_fetching` (no fetch function is called), `test_whole_writes_no_shares`, `test_area_basis_grid_never_opens_the_raster` (every cell `population_share_basis == "area"`), `test_batched_shares_equal_per_area_shares` (synthetic raster, 1e-12); keep the tiling test.
  - `tests/unit/test_custom_areas_resolution.py`: replace `test_the_areas_read_the_population_the_grid_reads` (~93-99) with `test_population_border_cells_follows_the_methodology`.
  - `tests/contract/test_custom_areas_contract.py` (~395-400): the `SimpleNamespace` grid gains `params` and `source_content_sha256`.
  - `tests/unit/test_loader_runner_result_params.py` (new): a fresh and a reused result carry this apply's resolved params and source digest.
  - `LoaderRunResult` is constructed directly in ~34 tests: the defaults keep them valid; touch none unless they fail.

- [ ] **Step 1:** Write the tests. **Step 2:** Run — FAIL. **Step 3:** Implement. **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto`, `tests/contract/test_custom_areas_contract.py` and `tests/integration/test_custom_areas_add_up.py` on both backends — PASS. **Step 5:** Commit `fix(custom-areas): read the grid's raster and digest, store shares only under the GHSCI method, one exactextract pass`.

### Task 4: Area kernels: lineage, z-scores, cache, names

**Files:** `src/ghsci/indicators/builtins/custom_areas.py`; tests in `tests/unit/test_custom_area_kernels.py`.
- Lineage: `_lineage(ctx, *, kept_null_weights: bool) -> dict[str, Any]` — base `population_boundary_lineage("share")` (from `src/ghsci/indicators/_weights.py`, the region's schema) under `"share"`, else `_BOUNDARY_LINEAGE`; add `cells_without_a_value` exactly when the kernel passed `keep_null_weights=True`. `area_population` and the z twins pass False; `_weighted_mean` passes its own flag. Remove `_STORED_LINEAGE`; fix the `_BOUNDARY_LINEAGE` docstring and the `_stored_shares` docstring ("the loader writes them under the GHSCI method"). Test `test_share_lineage_matches_the_region_schema`.
- Z twins: `_build_z_weighted` passes `keep_null_weights=False`; build the z twins from `composites._Z_COMPONENTS` (slug `area_pop_z_{base_slug}` unchanged; name `f"Population-weighted {z.publication.label[0].lower()}{z.publication.label[1:]}, per custom area"`), and derive `_Z_BASES` from that table instead of repeating it (~340-344). Test `test_z_twin_ignores_null_cells_under_count_weight`.
- Cache: under `"whole"` the `_cell_shares` cache key omits `basis`. Test `test_whole_computes_planar_shares_once`.
- Regenerate the rollup baseline.

- [ ] **Step 1:** Write the tests. **Step 2:** Run — FAIL. **Step 3:** Implement. **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` — PASS. **Step 5:** Commit `fix(custom-areas): region lineage schema, z twins skip null cells, one planar pass, readable names`.

### Task 5: Downloads wait only for required upstreams

**Files:** `src/ghsci/orchestration/dag.py` (~157): a download task's `depends_on_task_ids` lists required upstreams only. `src/ghsci/orchestration/orchestrator.py` (~987-1001): start a download when its required upstreams have results; pass `{up: loader_results[up] for up in spec.upstream_loaders}` to `_run_download`; remove the comment at ~989-993. Tests in `tests/unit/test_loader_optional_upstreams.py`: replace `test_download_task_waits_for_a_present_optional_upstream` (~327) with `test_download_task_does_not_depend_on_an_optional_upstream`, and `test_download_starts_once_a_planned_optional_upstream_ran` (~344) with `test_download_does_not_wait_for_an_optional_upstream`.

- [ ] **Step 1–5:** tests first, run (FAIL), implement, run `uv run pytest tests/unit -k "optional or download or orchestr" -q` and the orchestration integration tests (PASS), commit `fix(orchestration): downloads wait only for required upstreams`.

### Task 6: The record

**Files:** `docs/adr/0021-one-cell-transfer-rule.md` (Decision 2: area counts per file kind and the per-pair overlap test; the `grid_point_ownership` field; Decision 4: existing projects pinned by migrations `global/0004` and Postgres `0025`; Consequences: custom areas read the grid's raster and digest, no shares under legacy, one recompute accepted), `docs/architecture/11_INDICATOR_CATALOG.md` ("Destination summaries": the rule per grain as ADR 0021's table; ~130 "The loader always stores the shares" → under the GHSCI method), `docs/architecture/CONFIGURATION_REFERENCE.md:~92` (aligned legacy rules), `CHANGELOG.md`, `docs/architecture/METHODOLOGY_DECISIONS.md` if it lists methodology fields.

- [ ] **Step 1:** Edit; each claim names its function. **Step 2:** `uv run pytest tests/unit/test_loader_spec_parity.py -q` — PASS. **Step 3:** Commit `docs: point counts follow the file; grid point ownership field; custom areas read the grid's raster`.
