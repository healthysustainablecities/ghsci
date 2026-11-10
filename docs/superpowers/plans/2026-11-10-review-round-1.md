# Review Round 1 Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 15 findings of the first independent review of branch `design/one-cell-transfer-rule` (23ab83a vs main 4b42909).

**Architecture:** Point counts follow the file: a file whose areas do not overlap counts each point once (`one_owner`), an overlapping file counts a point in every area it touches; `point_owners` goes. Grid point ownership gets its own methodology field. The custom-areas loader stops resolving the population raster itself and reads the grid's resolved inputs from the grid's run result, measures shares only when the method uses them, and measures all areas in one exactextract pass.

**Tech Stack:** Python 3, shapely 2, numpy, exactextract, rasterio, DuckDB + Postgres, pytest.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md`, `docs/adr/0020-custom-area-grain.md`. Owner decisions (2026-11-10): (1) point counts in custom areas switch on the file — no overlap → counted once with the seeded tie-break; overlap anywhere → counted in every area that covers the point; (2) the grid point rule moves out of `population_border_cells` into its own methodology field.

## Global Constraints

- `legacy_v4_16` city and grid figures stay bit-for-bit; existing legacy parity tests pass untouched.
- The tie-break stays: seed `b"ghsci/adr-0021/point-tie"`, candidates ordered by geometry, never by id or input order; results of `one_owner` do not change.
- No existing loader's reuse key changes except where this plan says so (custom areas and green space, Task 4).
- Remove what the plan makes dead; add nothing it does not require; one implementation per rule.
- No attribution lines. `uv run pytest`; Postgres: `GHSCI_TEST_POSTGRES_DSN=postgresql://postgres@localhost:55432/ghsci_test` (start with `su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D /var/tmp/ghsci-pg -l /var/tmp/ghsci-pg/log -o '-p 55432 -k /tmp' start"` if down). Regenerate `tests/unit/rollup_catalog_baseline.json` with `uv run python tests/unit/test_rollup_catalog_snapshot.py` when a spec or description changes.

## Review Focus

1. A file mixing a district and its barrios: every barrio's destination/intersection count includes points on its edges (Task 1 `test_nested_file_counts_edges_in_every_area`).
2. A tiling file: counts unchanged from today and Σ areas == city (existing add-up integration test).
3. Fetch cache off: one population download per apply (Task 4 `test_custom_areas_reads_the_grids_raster_without_fetching`).
4. `legacy_v4_16` project with custom areas on a non-pixel grid: the loader computes no shares and cannot fail on the raster (Task 4).
5. Existing projects: `legacy_v0`/`v1` grid point counts unchanged by the new field (Task 2 parity tests).

---

### Task 1: Point counts follow the file

**Files:**
- Modify `src/ghsci/indicators/builtins/_spatial_ops.py`: delete `point_owners`; `one_owner` keys tied polygons by `(blake2b(wkb, digest_size=8).digest(), first index with that WKB)` and keeps the WKB only to compare on a 64-bit hash collision (results identical to today); add `owned_counts(points_xy, polygons) -> np.ndarray[int64]` = `np.bincount(owner[owner >= 0], minlength=len(polygons))`.
- Modify `src/ghsci/indicators/builtins/custom_areas.py`: one helper `_area_point_counts(ctx, inputs, points_xy) -> np.ndarray` — if any area's `FILE_OVERLAPS_ATTRIBUTE` is true, count with `points_per_polygon(points, polygons, predicate="covers")`, else `owned_counts`; `_dest_count_kernel` and `compute_area_intersection_count` call it (no other counting code); `_DestCount` drops the unused `noun` and stores `region_slug` (set from the same category key `count_slug` uses), `output_of` reads it; descriptions of the area destination and intersection counts state the rule ("each point once; a point on an edge two areas share in one of them, by a seeded draw — in a file whose areas overlap, in every area that touches it").
- Modify `src/ghsci/indicators/builtins/city_profile.py` grid destination/intersection kernels to use `owned_counts` where they bincount `one_owner` today.
- Tests: `tests/unit/test_point_owners.py` (delete `point_owners` tests; add `test_owned_counts`; keep every `one_owner` test unchanged and passing); `tests/unit/test_custom_area_kernels.py` (add `test_nested_file_counts_edges_in_every_area`: A=box(0,0,2,1), B1=box(0,0,1,1), B2=box(1,0,2,1) with `file_overlaps` true; points (1,0.5), (0,0.5), (0.5,0.5) → counts A=3, B1=3, B2=1; add `test_tiling_file_counts_each_point_once` for two tiles and an edge point → total 1).

**Interfaces:** `owned_counts(points_xy, polygons) -> np.ndarray[int64]`; `_area_point_counts(ctx, inputs, points_xy) -> np.ndarray`. `point_owners` no longer exists.

- [ ] **Step 1:** Write the failing tests above.
- [ ] **Step 2:** Run `uv run pytest tests/unit/test_point_owners.py tests/unit/test_custom_area_kernels.py -q` — Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and `tests/integration/test_custom_areas_add_up.py` on both backends — Expected: PASS; regenerate the rollup baseline.
- [ ] **Step 5:** Commit `fix(custom-areas): point counts follow the file — once in a tiling, in every touching area where areas overlap`.

### Task 2: Grid point ownership is its own methodology field

**Files:**
- Modify `src/ghsci/indicators/methodology.py`: add `grid_point_ownership: Literal["one_owner", "legacy_predicates"]` to `MethodologyPolicy` with a docstring ("how a destination or intersection on the edge two grid cells share is counted: `one_owner` — in one cell by the seeded draw (ADR 0021); `legacy_predicates` — legacy GHSCI's `ST_Intersects` for destinations (every touching cell) and `ST_Contains` for intersections (neither cell)"); presets `legacy_v0` and `v1` → `"one_owner"`, `legacy_v4_16` → `"legacy_predicates"`. Rewrite the `population_border_cells` docstring to list exactly what it governs after this plan: region population and density, regional population-weighted means, and the custom-area share source (stored shares under `"share"`, planar under `"whole"`).
- Modify `src/ghsci/indicators/builtins/city_profile.py` (`_grid_intersections` ~457, `_grid_destinations` ~609): branch on `grid_point_ownership`, not `population_border_cells`.
- Tests: the methodology preset/fingerprint tests (grep `population_border_cells` and preset tables under tests/unit); the grid edge tests in `tests/unit/test_grid_legacy_columns.py` and `tests/unit/test_city_profile_destinations.py` select the rule through the new field; `test_each_preset_sets_grid_point_ownership`.

- [ ] **Step 1:** Write `test_each_preset_sets_grid_point_ownership` and switch the grid edge tests to the new field.
- [ ] **Step 2:** Run them — Expected: FAIL.
- [ ] **Step 3:** Implement; if the methodology fingerprint pins a field list or a baseline, update it by the repo's mechanism and say which.
- [ ] **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` — Expected: PASS, legacy parity tests untouched.
- [ ] **Step 5:** Commit `refactor(methodology): grid point ownership is its own field`.

### Task 3: Area kernels: lineage, z-scores, cache, names

**Files:** `src/ghsci/indicators/builtins/custom_areas.py`; tests in `tests/unit/test_custom_area_kernels.py`.
- Lineage: under `"share"` area rows use `population_boundary_lineage(border_cells, missing_cells=...)` from `src/ghsci/indicators/_weights.py` (the region's schema); remove `_STORED_LINEAGE`; fix the `_BOUNDARY_LINEAGE` docstring; add `test_share_lineage_matches_the_region_schema`.
- Z-score twins: `_build_z_weighted` passes `keep_null_weights=False` (no legacy counterpart; a null z is not a zero z); add `test_z_twin_ignores_null_cells_under_count_weight`.
- Cache: under `"whole"` the `_cell_shares` cache key omits `basis` (both bases are the same planar shares); add `test_whole_computes_planar_shares_once`.
- Names: z twins' `name` = "Population-weighted " + the base indicator's own `name` (read from the registry) + ", per custom area"; slugs unchanged; regenerate the rollup baseline.

- [ ] **Step 1:** Write the three tests. **Step 2:** Run — Expected: FAIL. **Step 3:** Implement. **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` — Expected: PASS. **Step 5:** Commit `fix(custom-areas): region lineage schema, z twins skip null cells, one planar pass, readable names`.

### Task 4: The custom-areas loader reads the grid's raster

**Files:**
- Modify `src/ghsci/loaders/result.py`: `LoaderRunResult.params: dict[str, Any]` — the loader's params as resolved in this apply (after `resolve_runtime_params`); set at both construction sites in `src/ghsci/loaders/runner.py` (~439 fresh, ~1065 reused) from the resolved `params` of that loader.
- Modify `src/ghsci/loaders/builtins/custom_areas.py`: remove `CustomAreasLoaderParams.population`, `key_params`, `resolve_runtime_params` and the population part of `source_fingerprint` (the grid's identity is already in this loader's reuse key through the `raster_grid` upstream); add `population_border_cells: Literal["share", "whole"]`; in `derive`, under `"whole"` write no shares (the kernels use planar shares there); under `"share"` read `RasterGridLoaderParams.model_validate(upstreams["raster_grid"].params)`, open the raster only if some area touches a cell whose `population_share_basis` is `"pixels"`, and compute all areas' pixel shares in one `exact_extract` call over every (area, cell) piece, split back by area.
- Modify `src/ghsci/loaders/builtins/_grid_allocation.py`: `boundary_shares`/`population_shares` accept many boundaries in one pass (or a new `pieces_population(...)` the per-area code splits) — one implementation used by the region path and the area path; rename the geometry error context to "cell inside the boundary".
- Modify `src/ghsci/orchestration/resolver/apply_resolution.py`: custom-areas params drop `population`, add `population_border_cells` from the resolved methodology.
- Tests: `tests/unit/test_custom_areas_loader.py` (`test_custom_areas_reads_the_grids_raster_without_fetching`: the grid's result carries a source_path and no fetch is attempted by the custom-areas loader; `test_whole_writes_no_shares`; `test_pixel_grid_never_opens_the_raster`; `test_batched_shares_equal_per_area_shares` on the synthetic raster within 1e-12; keep the tiling-adds-up test); `tests/unit/test_custom_areas_resolution.py`; a runner test that `params` on a reused result equals the resolved params of this apply.

- [ ] **Step 1:** Write the tests. **Step 2:** Run — Expected: FAIL. **Step 3:** Implement. **Step 4:** Run `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto`, `tests/contract/test_custom_areas_contract.py` and `tests/integration/test_custom_areas_add_up.py` on both backends — Expected: PASS. **Step 5:** Commit `fix(custom-areas): read the grid's raster, measure only what the method uses, one exactextract pass`.

### Task 5: Downloads wait only for required upstreams

**Files:** `src/ghsci/orchestration/orchestrator.py` (~987-1001), `src/ghsci/orchestration/dag.py` (~157): a download task depends on, and waits for, required upstreams only; optional upstreams are not in `depends_on_task_ids`; remove the comment describing the old misleading row. Tests: replace `test_download_starts_once_a_planned_optional_upstream_ran` with `test_download_does_not_wait_for_an_optional_upstream`.

- [ ] **Step 1–5:** test first, run (FAIL), implement, run `uv run pytest tests/unit -k "optional or download or orchestr" -q` and the orchestration integration tests (PASS), commit `fix(orchestration): downloads wait only for required upstreams`.

### Task 6: The record

**Files:** `docs/adr/0021-one-cell-transfer-rule.md` (Decision 2 table: area counts per file kind; the new methodology field; Decision 4: "existing projects are pinned by migrations global/0004 and Postgres 0025"; Consequences: custom areas read the grid's raster; no shares under legacy), `docs/architecture/11_INDICATOR_CATALOG.md` ("Destination summaries": the rule per grain, as ADR 0021's table), `CHANGELOG.md`, `docs/architecture/specs/loaders/custom_areas.md` (params), `docs/architecture/METHODOLOGY_DECISIONS.md` if it lists methodology fields.

- [ ] **Step 1:** Edit; each claim names its function. **Step 2:** `uv run pytest tests/unit/test_loader_spec_parity.py -q` — PASS. **Step 3:** Commit `docs: point counts follow the file; grid point ownership field; custom areas read the grid's raster`.
