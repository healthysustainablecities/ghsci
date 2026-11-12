# One Cell Transfer Rule Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every grid value reaches the city or a custom area by one rule — the share of the cell inside the boundary — so areas that tile the city add up to it, and the GHSCI method becomes the default again.

**Architecture:** The region already uses the rule under `population_border_cells="share"` (edge multiplier `analysis_region_overlap_fraction`, from `population_shares`). We generalise that function from "the region" to "any boundary", run it for each custom area inside `CustomAreasLoader` (which gains the `raster_grid` upstream and the population raster), store the shares on each `custom_area` feature, and make the area kernels read them. Point counts become one-owner. Defaults flip to the canonical grid with `legacy_v0`; `legacy_v4_16` stays opt-in and unchanged.

**Tech Stack:** Python 3, shapely 2, exactextract, rasterio, pydantic, DuckDB + Postgres backends, pytest (tiers in `docs/architecture/15_TESTING.md`), Svelte 5 frontend.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md`

## Global Constraints

- `legacy_v4_16` results must stay bit-for-bit: the existing Las Palmas parity tests (379,235 people, 10,192 per km²) keep passing untouched.
- Under `population_border_cells="whole"` custom areas keep ADR 0020's planar rule; the new rule applies under `"share"` only.
- Shares are capped to [0, 1]; a cell with no people keeps its area share (as `population_shares` does today).
- A point on a shared edge belongs to exactly one boundary: the one that `covers` it with the lowest feature id (string order of the id).
- Percentages within 1e-9 of a declared bound are snapped to the bound; anything further stays flagged `suspect`.
- Existing projects keep the method and grid they resolve to today (pin by migration, as `global/0003` did).
- No attribution lines in commits or PRs (`.claude/settings.json`).
- Run tests with `uv run pytest` (`uv sync` first in a fresh clone).

## Review Focus

1. An area file whose polygons overlap: each area's shares are its own, nothing is renormalised; the additivity check applies only to tiling files (`file_overlaps` false). → Task 3 test `test_overlapping_areas_keep_their_own_shares`.
2. An area entirely inside one cell (smaller than a cell): population = share × cell people, never 0 and never the whole cell. → Task 2 test `test_area_inside_one_cell`.
3. A project on a 1000 m canonical grid on a coast: area people come from pixels, so a coastal area does not put people in the sea. → Task 2 test `test_coarse_cell_people_follow_pixels`.
4. A point exactly on the edge shared by two areas or two cells is counted once. → Task 4 tests.
5. A legacy project (`legacy_v4_16`) with custom areas: values unchanged and the area summary says the areas do not add up to the city. → Task 3 and Task 8 tests.

---

### Task 1: One share function for any boundary

**Files:**
- Modify: `src/ghsci/loaders/builtins/_grid_allocation.py:529-598` (`population_shares`)
- Modify: `src/ghsci/loaders/builtins/_raster_grid_canonical.py:445`, `src/ghsci/loaders/builtins/_raster_grid_strategies.py:198` (callers)
- Modify: `src/ghsci/loaders/builtins/_raster_grid_emit.py:141-149` (stamp the basis)
- Test: `tests/unit/test_boundary_shares.py` (new)

**Interfaces:**
- Produces: `boundary_shares(cells_4326: Sequence[Any], cell_people: Sequence[float], boundary_4326: Any, *, src: Any | None, params: RasterGridLoaderParams, source_profile: RasterSourceProfile | None, cells_are_pixels: bool) -> tuple[list[float], list[float]]` returning `(area_shares, people_shares)`. Area shares come from `AnalysisRegionOverlap(boundary_4326).evaluate(cells_4326)[0]`; people shares from `population_shares` when `not cells_are_pixels`, else equal to the area shares.
- Produces: `population_shares(cells_4326, area_fractions, cell_people: Sequence[float], *, boundary_4326, src, params, source_profile=None) -> list[float]` — `allocations` replaced by `cell_people` (only `valid_value` was read), `region_4326` renamed `boundary_4326`.
- Produces: region edge attribute `population_share_basis: Literal["area", "pixels"]`, stamped next to `analysis_region_overlap_fraction`.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_boundary_shares.py` (`pytestmark = pytest.mark.unit`), on a synthetic in-memory GeoTIFF of 10×10 pixels where the left five columns hold 20 people each and the right five 0:
  - `test_halves_add_up_to_the_whole`: one cell covering the raster; boundary = whole raster, left half, right half. `people_shares` of left + right == whole within 1e-12; `area_shares` likewise.
  - `test_coarse_cell_people_follow_pixels`: same cell, boundary = left half → `area_shares == [0.5]` (±1e-9), `people_shares == [1.0]` (±1e-9).
  - `test_cells_are_pixels_uses_area`: `cells_are_pixels=True`, `src=None` → `people_shares == area_shares`.
  - `test_empty_cell_keeps_area_share`: all-zero raster → `people_shares == area_shares`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_boundary_shares.py -v` — Expected: FAIL, `ImportError: boundary_shares`.
- [ ] **Step 3: Implement** `boundary_shares` and the `population_shares` signature change in `_grid_allocation.py`; update both callers to pass `[a.valid_value for a in allocations]` and `boundary_4326=overlap.region`; stamp `population_share_basis` (`"area"` when the caller's `cells_are_pixels` / `raster_pixels` / `legacy_grid` path skipped `population_shares`, else `"pixels"`).
- [ ] **Step 4: Run** `uv run pytest tests/unit/test_boundary_shares.py tests/unit -k "raster_grid or allocation or population_share" -v` — Expected: PASS, and no change in existing raster-grid tests.
- [ ] **Step 5: Commit** `refactor(grid): one share function for any boundary (ADR 0021)`.

### Task 2: Custom areas carry their cells' shares

**Files:**
- Modify: `src/ghsci/loaders/builtins/custom_areas.py` (params, `upstream_loaders`, `source_fingerprint`, `resolve_runtime_params`, `derive`)
- Modify: `src/ghsci/orchestration/resolver/apply_resolution.py:761-780` (pass the population params)
- Test: `tests/unit/test_custom_areas_loader.py`

**Interfaces:**
- Consumes: `boundary_shares` (Task 1); `RasterGridLoader.resolve_runtime_params`; the upstream grid's `applied["features"]` (cells, 4326 WKB), `applied["observations"]` with `attribute_key == "population_total"` (read as `SamplePointLoader._load_cell_population` does), and the region edges' `population_share_basis`.
- Produces: `CustomAreasLoaderParams.population: dict[str, Any] | None` — the exact dict the resolver gives the `raster_grid` role.
- Produces: on each `custom_area` feature, attributes `CELL_AREA_SHARES_ATTRIBUTE = "cell_area_shares"` and `CELL_PEOPLE_SHARES_ATTRIBUTE = "cell_people_shares"`, each `{str(cell id): share}` with share > 0 only, keys sorted.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_custom_areas_loader.py`, reusing its fixtures plus a fake `raster_grid` upstream with four cells and the synthetic raster of Task 1:
  - `test_tiling_areas_shares_add_up_to_region_shares`: two areas splitting the region; for every cell, Σ over areas of `cell_people_shares` == the cell's region edge share within 1e-9.
  - `test_area_inside_one_cell`: an area 1/4 of one cell, uniform pixels → `cell_people_shares == {cell: 0.25}` (±1e-9).
  - `test_coarse_cell_people_follow_pixels`: as Task 1's case, via the loader.
  - `test_population_raster_changes_the_fingerprint`: two param dicts differing only in the raster file → different `source_fingerprint`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_custom_areas_loader.py -v` — Expected: the four new tests FAIL.
- [ ] **Step 3: Implement.** Add `"raster_grid"` to `upstream_loaders`; `resolve_runtime_params` delegates `params["population"]` to `RasterGridLoader.resolve_runtime_params` (the fetch cache reuses the download); `source_fingerprint` adds `RasterGridLoader.source_fingerprint(population)`; `derive` opens the raster once with `rasterio.open`, calls `boundary_shares` per area with `cells_are_pixels = basis == "area"`, and writes the two attributes. In `apply_resolution.py` set `"population": params_by_role["raster_grid"]` (copy) for the role.
- [ ] **Step 4: Run** `uv run pytest tests/unit/test_custom_areas_loader.py tests/unit/test_custom_areas_resolution.py tests/contract/test_custom_areas_contract.py -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(custom-areas): measure each area's cell shares as the region's are (ADR 0021)`.

### Task 3: Area kernels read the stored shares

**Files:**
- Modify: `src/ghsci/indicators/builtins/custom_areas.py:118-154` (`_cell_shares`), `:77-82` (lineage), `:449-468` (`area_population`)
- Test: `tests/unit/test_custom_area_kernels.py`

**Interfaces:**
- Consumes: the two attributes from Task 2; `methodology_field(ctx, "population_border_cells", ...)`.
- Produces: `_cell_shares(ctx, inputs, *, basis: Literal["people", "area"] = "people") -> dict[area id, dict[cell id, float]]`. Under `"whole"` it returns ADR 0020's planar shares for either basis (today's code, unchanged).

- [ ] **Step 1: Write the failing tests:**
  - `test_shares_come_from_the_area_under_share`: area features carrying `cell_people_shares={c: 0.3}` → `_cell_shares(...)[area][c] == 0.3` regardless of geometry.
  - `test_whole_keeps_planar_rule`: same features, methodology `legacy_v4_16` → today's planar value.
  - `test_overlapping_areas_keep_their_own_shares`: two overlapping areas each with share 0.8 of one cell → `compute_area_population` gives 0.8·P for each.
  - lineage of `area_pop_*` rows under `"share"` reads `{"weight": "cell_share", "assumption": "uniform_population_within_source_pixel"}`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_custom_area_kernels.py -v` — Expected: new tests FAIL.
- [ ] **Step 3: Implement** the branch in `_cell_shares` (cache key gains the basis), the lineage constant, and pass `basis="people"` from `_weighted_mean` and `compute_area_population`.
- [ ] **Step 4: Run** `uv run pytest tests/unit/test_custom_area_kernels.py tests/unit/test_area_summary.py tests/decorator/test_custom_area_specs.py -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(custom-areas): weight by the stored cell shares (ADR 0021)`.

### Task 4: Points belong to one boundary

**Files:**
- Modify: `src/ghsci/indicators/builtins/custom_areas.py` (`_points_in_areas`), `src/ghsci/indicators/builtins/city_profile.py:580-602` (`_grid_destinations`)
- Create area twins for the nine `grid_dest_count_*` in `src/ghsci/indicators/builtins/custom_areas.py`, named `area_dest_count_<category>` with the same category list `_grid_destinations` is registered over
- Test: `tests/unit/test_custom_area_kernels.py`, `tests/unit/test_city_profile_destinations.py` (new if absent)

**Interfaces:**
- Produces: `one_owner(points_xy: np.ndarray, polygons: np.ndarray, owner_ids: Sequence[str]) -> np.ndarray` in `src/ghsci/indicators/builtins/_spatial_ops.py`: for each point, the index of the lowest-id polygon that `covers` it, or -1.

- [ ] **Step 1: Write the failing tests:** `test_point_on_shared_edge_counted_once` for areas and for cells (two unit squares sharing x=1, point at (1, 0.5) → counts [1, 0] by id order); `test_area_dest_counts_add_up_to_region` (tiling areas, Σ area counts == region count).
- [ ] **Step 2: Run** `uv run pytest tests/unit -k "shared_edge or area_dest" -v` — Expected: FAIL.
- [ ] **Step 3: Implement** `one_owner` with an `STRtree.query(..., predicate="covers")` then a min over the id order per point; use it in `_points_in_areas`, `_grid_destinations` (only under `"share"`; `"whole"` keeps `intersects` for legacy parity) and the new twins.
- [ ] **Step 4: Run** `uv run pytest tests/unit -k "custom_area or destination" -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(indicators): a point counts in one place; area destination counts (ADR 0021)`.

### Task 5: Green cover for areas, as a rate over land

**Files:**
- Modify: `src/ghsci/loaders/builtins/greenness.py:334` (also emit `ndvi_valid_share` for grid cells)
- Modify: `src/ghsci/indicators/builtins/custom_areas.py` (new `area_green_cover_pct`)
- Test: `tests/unit/test_custom_area_kernels.py`, greenness loader unit test file

**Interfaces:**
- Consumes: `_cell_shares(..., basis="area")`; cell observations `green_share` and `ndvi_valid_share`; cell area from the cell feature (`area_km2` attribute).
- Produces: `area_green_cover_pct = 100 · Σ s·A·valid·green / Σ s·A·valid`, `valid_min=0`, `valid_max=100`.

- [ ] **Step 1: Write the failing test** `test_area_green_cover_is_a_rate_over_land`: two cells, A equal, valid 1.0 and 0.5, green 1.0 and 0.0, area covering both whole → 100·1/1.5 = 66.666…; and a test that the greenness loader writes `ndvi_valid_share` per cell.
- [ ] **Step 2: Run** them — Expected: FAIL.
- [ ] **Step 3: Implement** the observation and the indicator; register it in `AREA_TWINS`.
- [ ] **Step 4: Run** `uv run pytest tests/unit -k "green" -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(custom-areas): green cover per area (ADR 0021)`.

### Task 6: Walkability z-scores for areas

**Files:**
- Modify: `src/ghsci/indicators/builtins/custom_areas.py:214` (`_WEIGHTED`) and the rollup catalogue entry the three z slugs need
- Modify: `tests/unit/rollup_catalog_baseline.json`
- Test: `tests/unit/test_custom_area_kernels.py`

**Interfaces:**
- Produces: `area_pop_z_local_nh_population_density`, `area_pop_z_local_nh_intersection_density`, `area_pop_z_local_daily_living`, population-weighted means of the cell z-scores through `_weighted_mean`.

- [ ] **Step 1: Write the failing test** `test_area_z_is_weighted_mean_of_cell_z`: cells z = [1, -1], people [3, 1], shares 1 → 0.5.
- [ ] **Step 2: Run** — Expected: FAIL (slug not registered).
- [ ] **Step 3: Implement** the three `Rollup` rows and the area twins; regenerate the baseline with the repo's existing baseline-update command (see the header of `rollup_catalog_baseline.json`'s test).
- [ ] **Step 4: Run** `uv run pytest tests/unit -k "rollup_catalog or custom_area" -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(custom-areas): walkability z-scores per area (ADR 0021)`.

### Task 7: Percentages land on their bounds

**Files:**
- Modify: `src/ghsci/indicators/_result_writer.py:135-160, 205-220`
- Modify: `src/ghsci/storage/duckdb/indicator_result.py:1005-1150`, `src/ghsci_server/storage_postgres/indicator_result.py:1149` (SQL rollups)
- Test: `tests/unit/test_result_writer_bounds.py` (new), the rollup contract test for both backends

**Interfaces:**
- Produces: `snap_to_bounds(values: np.ndarray, valid_min: float | None, valid_max: float | None, tol: float = 1e-9) -> np.ndarray`, applied before the out-of-bounds check; SQL rollups wrap the weighted mean in the same snap (`CASE WHEN v > max AND v - max <= 1e-9 THEN max …`).

- [ ] **Step 1: Write the failing tests:** `snap_to_bounds([100.00000000000004, 99.0, 100.1], 0, 100)` → `[100.0, 99.0, 100.1]`; persisted flag for 100.00000000000004 is `ok`, for 100.1 `suspect`; contract test: weighted mean of all-100 cells is exactly 100 on DuckDB and Postgres.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest tests/unit/test_result_writer_bounds.py tests/contract -k rollup -v` — Expected: PASS.
- [ ] **Step 5: Commit** `fix(indicators): a mean of 100s is stored as 100 (ADR 0021)`.

### Task 8: GHSCI method is the default again; legacy says areas do not add up

**Files:**
- Modify: `src/ghsci/settings/project_config.py:120,196` (defaults → `"legacy_v0"`, `CanonicalGridAggregation(method="canonical")`)
- Modify: `svelte/src/lib/stores/project/defaults.ts:176-177`
- Create: `src/ghsci/migrations/v1/global/0004_pin_legacy_defaults.sql`, `src/ghsci_server/storage_postgres/migrations/0025_pin_legacy_defaults.sql` (+ `CHECKSUMS.txt`), mirroring `global/0003`: write `{"methodology": "legacy_v4_16"}` and `{"aggregation": {"method": "legacy_grid"}}` into drafts missing the key
- Modify: the area-summary route (`GET …/area-summary`) to add `"adds_up_to_region": bool` to the collection's properties (false under `"whole"` or when `file_overlaps`)
- Modify: `src/ghsci/settings/examples.py:147,302` — the Las Palmas example keeps `legacy_v4_16` only where it exists to show parity; otherwise default
- Modify: `tests/fixtures/project_config_schema_baseline.json`
- Docs: `docs/architecture/METHODOLOGY_DECISIONS.md` ("The default method is legacy GHSCI 4.16" → revisited 2026-11-08, pointing to ADR 0021), `docs/architecture/11_INDICATOR_CATALOG.md:130`, ADR 0020 consequences line, `04_CONFIGURATION_MANAGEMENT.md`
- Test: `tests/unit/config/test_reference_example.py`, migration tests next to the 0003 ones, `tests/unit/test_area_summary.py`, `svelte/src/lib/stores/project-store.svelte.test.ts`

- [ ] **Step 1: Write the failing tests:** a fresh `ProjectConfig()` has `methodology == "legacy_v0"` and `aggregation.method == "canonical"`; a stored draft without the keys resolves to `legacy_v4_16`/`legacy_grid` after migration on both backends; area summary under `legacy_v4_16` has `adds_up_to_region is False`, under `legacy_v0` with a tiling file `True`; the Svelte default store test expects the new defaults.
- [ ] **Step 2: Run** `uv run pytest tests/unit/config tests/unit/test_area_summary.py -v` and `cd svelte && npm test -- project-store` — Expected: FAIL.
- [ ] **Step 3: Implement**, then update the docs listed above.
- [ ] **Step 4: Run** the same commands plus `uv run pytest tests/contract -k migration -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(settings): the GHSCI method is the default again (ADR 0021)`.

### Task 9: Las Palmas proves the areas add up

**Files:**
- Test: `tests/integration/test_custom_areas_add_up.py` (new, marked like the other Las Palmas integration tests)

- [ ] **Step 1: Write the test:** a Las Palmas run on defaults with an 8-area file that tiles the analysis region (build it by splitting the region bbox into a 4×2 lattice and clipping). Assert Σ `area_population` == `region_population` within `REL_TOL`, the region's `pop_pct_access_500m_*` equals the `area_population`-weighted mean of the areas' `area_pop_pct_access_500m_*` within `REL_TOL`, Σ `area_dest_count_*` == region count exactly, and the same run under `legacy_v4_16` still gives 379,235.
- [ ] **Step 2: Run** it once with `REL_TOL = 1e-9`. If it fails only on tolerance, set `REL_TOL` to 10× the observed maximum relative gap (it must stay ≤ 1e-6; if it does not, stop and report — the cell geometries differ between the grid and the areas) and record the observed gap and the default-run population in ADR 0021's Consequences.
- [ ] **Step 3: Commit** `test(custom-areas): tiled areas add up to Las Palmas (ADR 0021)`.
