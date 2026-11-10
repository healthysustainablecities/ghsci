# Review Round 2 Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 7 minor findings of the second independent review of branch `design/one-cell-transfer-rule` (23e7970 vs main 4b42909).

**Architecture:** Resampled Standard-grid cells get their border shares from the source pixels like every other multi-pixel cell. Identical area geometries count as an overlap. The bounds snap+flag and the legacy grid-point test each get one helper. "Restore default settings" keeps the grid and method of a project whose population raster is an upload. Docs record the snap exception to legacy parity and the `population_share_basis` attribute.

**Tech Stack:** Python 3, shapely 2, numpy, exactextract, rasterio, Svelte 5 + TypeScript, pytest, vitest.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md`. Owner decisions (2026-11-10): (1) snapping to bounds stays under every method; the parity claim states the exception "bit-for-bit except values within 1e-9 × max(1, |bound|) of a declared bound, which are stored at the bound"; (2) resampled Standard-grid cells (`legacy_grid`, `raster_pixels` with `resample_m`) are split on the original raster's pixels; (3) "Restore default settings" keeps the current grid and method for a project whose population source is an upload.

## Global Constraints

- `legacy_v4_16` city and grid figures unchanged (the parity tests pass untouched); a legacy run ignores the people shares (`population_border_cells == "whole"`), so stamping them changes no legacy figure.
- One implementation per rule; remove what becomes dead; no attribution lines.
- `uv run pytest`; Postgres DSN `postgresql://postgres@localhost:55432/ghsci_test` (if down: `su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D /var/tmp/ghsci-pg -l /var/tmp/ghsci-pg/log -o '-p 55432 -k /tmp' start"`). Svelte: `cd svelte && npm test -- <pattern>` and `npm run check`.

## Review Focus

1. A GHSCI-method project on a 1000 m Standard grid on a coast: border cells split by pixels, people not put in the sea (Task 1).
2. Native `raster_pixels` without `resample_m`: unchanged, basis `"area"` (Task 1).
3. A file with two identical polygons: counts independent of row order (Task 2).
4. Restore on a project with an uploaded raster: next run does not fail (Task 3).

---

### Task 1: Resampled Standard-grid cells are split on the source pixels

**Files:**
- Modify the `raster_pixels` pass in `src/ghsci/loaders/builtins/raster_grid.py` (~1040, the `resampled_source` block) and/or `src/ghsci/loaders/builtins/_raster_grid_core.py` / `_raster_grid_emit.py`: when `params.resample_m` is set, compute the border cells' people shares with `population_shares` (from `_grid_allocation.py`) against the ORIGINAL raster (`params.source_path` before resampling, opened and validated as the canonical path does), with each resampled cell's `valid_value` as its people and its geodesic area fraction as `area_fractions`; stamp them as `analysis_region_overlap_fraction` and `population_share_basis="pixels"`. Without `resample_m` (cells are the native pixels) nothing changes: area fraction, basis `"area"`. Fix the comment "Cells here are source pixels" (`_raster_grid_core.py:~489`) to say when that holds, and the `_raster_grid_emit.py:~150` comment likewise.
- The custom-areas loader needs no change: it reads `upstreams["raster_grid"].params.source_path` (the original raster) and the per-cell basis.
- Tests: `tests/unit/test_raster_grid_resample_shares.py` (new): a synthetic raster with people only in the left half; `raster_pixels` with `resample_m` = 10× the pixel size over a region whose edge splits a resampled cell → that cell's basis is `"pixels"` and its share equals the pixel-measured share (≈1.0 when all its people are inside), not the area fraction (≈0.5); a native `raster_pixels` run (no `resample_m`) keeps basis `"area"` and the area fraction. Legacy parity tests (the `legacy_v4_16` Las Palmas reference tests, e.g. `tests/unit/config/test_reference_example.py`, `tests/unit/test_indicator_families.py`) pass unchanged.

- [ ] **Step 1:** Write the tests. **Step 2:** Run — FAIL. **Step 3:** Implement. **Step 4:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and `tests/integration/test_custom_areas_add_up.py` on both backends — PASS. **Step 5:** Commit `fix(grid): resampled Standard-grid cells are split on the source pixels (ADR 0021)`.

### Task 2: Identical areas overlap; one bounds gate; one legacy-points test

**Files:**
- `src/ghsci/loaders/builtins/custom_areas.py` (`_file_overlaps`): a pair whose clipped geometries are equal (`shapely.equals`) counts as an overlap regardless of width (identical areas cannot be told apart by geometry, so the seeded draw would depend on row order). Test `test_identical_areas_make_the_file_overlap` (two identical thin boxes, mean width < 10 m → True).
- `src/ghsci/indicators/builtins/_spatial_ops.py` (`one_owner` docstring): note that identical candidate polygons are interchangeable, and that custom-area files with identical areas never reach the draw.
- `src/ghsci/indicators/_result_writer.py` + `src/ghsci/indicators/_values_digest.py`: one `bounds_gate(values: np.ndarray, spec) -> tuple[np.ndarray, np.ndarray]` (snapped values, out-of-bounds mask) and its scalar twin `bounds_gate_value(value, spec) -> tuple[float | None, bool]`, both in `_result_writer.py`; `to_persisted_batch`, `iter_persisted_rows`, `intermediate_values`, `_batch_columns`, `_row_columns` use them and nothing else repeats snap-then-flag. Existing bound and digest tests pass unchanged; add `test_bounds_gate_matches_snap_then_flag`.
- `src/ghsci/indicators/builtins/city_profile.py`: `_legacy_grid_points(ctx) -> bool` used by both grid kernels (~459, ~613).

- [ ] **Step 1:** Write the tests. **Step 2:** Run — FAIL. **Step 3:** Implement. **Step 4:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and the aggregate-by-parent and custom-areas contract tests on both backends — PASS. **Step 5:** Commit `refactor: identical areas overlap; one bounds gate; one legacy-points test`.

### Task 3: Restore defaults keeps an upload's grid

**Files:**
- `svelte/src/lib/stores/project/defaults.ts` (`restoreDefaultSettings` ~177): if the population source is an upload (the same predicate `PopulationSourceEditor.svelte` uses for upload mode), keep `cfg.aggregation` and `cfg.methodology` as they are; otherwise set the defaults as today.
- `svelte/messages/en.json` (~291) and `es.json` (and the review file if it mirrors): the restore description adds "A project whose population raster is an upload keeps its grid and method." (Spanish equivalent).
- Tests: `svelte/src/lib/stores/project-store.svelte.test.ts` (or the defaults test file): restore on an upload project keeps grid and methodology; restore on a fetched-preset project moves to the defaults.

- [ ] **Step 1:** Write the tests. **Step 2:** `cd svelte && npm test -- project` — FAIL. **Step 3:** Implement. **Step 4:** `npm test -- project` and `npm run check` — PASS. **Step 5:** Commit `fix(settings): restoring defaults keeps an uploaded raster's grid`.

### Task 4: The record

**Files:**
- `docs/adr/0021-one-cell-transfer-rule.md` and `src/ghsci/indicators/methodology.py` (the `legacy_v4_16` docstring): wherever legacy parity is stated "bit-for-bit", add the snap exception (decision 1 above).
- `docs/architecture/specs/loaders/raster_grid.md` (attribute table ~186) and `docs/architecture/LOADER_CONFIGURATION.md` (~160): `population_share_basis` — values `"area"` (cells are the native source pixels) and `"pixels"` (multi-pixel cells, including resampled ones; shares measured on the source pixels), producers, and that `CustomAreasLoader` reads it.
- `src/ghsci/indicators/builtins/custom_areas.py` module docstring (~11-20): the people share is the stored share under "share", planar under "whole"; list every family the module registers; drop the copied `_percent` comment in `compute_area_green_cover`.
- `tests/integration/test_destination_summaries_worker.py` (~133-136): the comment names `grid_point_ownership`; `tests/unit/test_city_profile_destinations.py` (~45): drop the dead `rule is None` branch (or add a no-methodology test).
- `CHANGELOG.md`: resampled grid shares on pixels; restore keeps an upload's grid.

- [ ] **Step 1:** Edit. **Step 2:** `uv run pytest tests/unit/test_loader_spec_parity.py tests/unit/test_city_profile_destinations.py -q` — PASS. **Step 3:** Commit `docs: snap exception to legacy parity; population_share_basis; module docs`.
