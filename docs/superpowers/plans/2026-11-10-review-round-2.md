# Review Round 2 Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 7 minor findings of the second independent review of branch `design/one-cell-transfer-rule` (23e7970 vs main 4b42909).

**Architecture:** Every multi-pixel cell's people share is a true fraction measured on the source pixels — P(cell ∩ boundary) ÷ P(cell), both from one exactextract pass — for the region (including resampled Standard-grid cells) and for custom areas; the stored cell value only decides which cells hold people. Identical area geometries count as an overlap. The bounds snap+flag and the legacy grid-point test each get one helper. "Restore default settings" keeps the grid and method of a project whose population raster is an upload. Docs record the snap exception to legacy parity and the `population_share_basis` attribute.

**Tech Stack:** Python 3, shapely 2, numpy, exactextract, rasterio, Svelte 5 + TypeScript, pytest, vitest.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md`. Owner decisions (2026-11-10): (1) snapping stays under every method; parity is "bit-for-bit except values outside a declared bound by at most 1e-9 × max(1, |bound|), which are stored at the bound"; (2) resampled Standard-grid cells (`legacy_grid`, `raster_pixels` with `resample_m`) are split on the original raster's pixels; (3) the people share of a multi-pixel cell is P(cell ∩ boundary) ÷ P(cell), both measured on the source pixels in one call; (4) "Restore default settings" keeps the current grid and method for a project whose population source is an upload.

## Global Constraints

- `legacy_v4_16` city and grid values unchanged. Legacy runs never read the people shares (`_multiplier_source` returns None under "whole", `_input_resolver.py:~1190`; region population and touching-cells read only `cell_overlap` keys, `city_profile.py:~266-274, ~502`; containment edges use the area fraction, `_raster_grid_emit.py:~168-170`; the planar fraction reads `analysis_region_area_fraction`). Restamped attributes change legacy result fingerprints, so legacy runs recompute once; values do not move.
- One implementation per rule; remove what becomes dead; no attribution lines.
- `uv run pytest`; Postgres DSN `postgresql://postgres@localhost:55432/ghsci_test` (if down: `su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D /var/tmp/ghsci-pg -l /var/tmp/ghsci-pg/log -o '-p 55432 -k /tmp' start"`). Svelte: `cd svelte && npm test -- <pattern>` and `npm run check`.

## Review Focus

1. A GHSCI-method project on a 1000 m Standard grid on a coast: border cells split by pixels, people not put in the sea (Task 1).
2. Native `raster_pixels` without `resample_m`: unchanged, basis `"area"` (Task 1).
3. A file with two identical polygons: counts independent of row order (Task 2).
4. Restore on a project with an uploaded raster: next run does not fail (Task 3).

---

### Task 1: Multi-pixel cells' people shares are a fraction measured on the source pixels

**Files:**
- Modify `src/ghsci/loaders/builtins/_grid_allocation.py`: `population_shares` measures both numerator and denominator with ONE `pieces_population` call — the boundary pieces (cell ∩ boundary, for cells with 0 < area fraction < 1 and stored value > 0) and the same cells' whole footprints — and returns `min(1, max(0, P(piece) / P(cell)))`; `P(cell) == 0` keeps the area fraction; no coverage (None) keeps the area fractions, as today. `cell_people` stays a parameter only to select which cells hold people (> 0); the docstring states the rule. No second implementation.
- Modify `src/ghsci/loaders/builtins/custom_areas.py` (`_cell_shares`): for basis-"pixels" cells use the same rule — P(cell ∩ area) ÷ P(cell) from one `pieces_population` call over all (area, cell) pieces plus each involved cell's footprint; the stored `value_numeric` only selects cells with people. The region and areas therefore use the same denominator, and areas tiling the city add up exactly.
- Modify `src/ghsci/loaders/builtins/raster_grid.py` (`RasterGridLoader.derive_columnar`, right after the `with resampled_source(...)` block, when `resample_audit is not None`): restamp the batch in place (as `stamp_planar_fractions` does) — for every cell, from `batch.features.geometry_wkb` and its `analysis_region_area_fraction`, compute people shares with `population_shares` against the ORIGINAL raster (`params.source_path`, the original `params` — not `pixel_params` — with its band/nodata, validated by `validate_raster_source`), boundary `AnalysisRegionOverlap(analysis_region_polygon_4326).region`; set `analysis_region_overlap_fraction` to them and `population_share_basis="pixels"` on every cell of the run. No change to `_raster_grid_core.py`, the arrayops path or `_raster_grid_emit.py` code; reword their comments (`_raster_grid_core.py:~489`, `_raster_grid_emit.py:~94-95, ~150`): "cells are pixels of the raster read; a resampled run is restamped in `derive_columnar`".
- Tests (in `tests/unit/test_raster_grid_loader.py`, resample section, reusing `_resample_params`, `_mollweide_counts`, `_mollweide_regions` ~2014-2085): a synthetic raster where the split resampled cell's people sit only in the source pixels on the inside of the region edge, the edge lying on a source-pixel boundary through that cell → the cell's basis is `"pixels"` and its share ≥ 0.99 while its area fraction ≈ 0.5; a native `raster_pixels` run without `resample_m` keeps basis `"area"` and the area fraction. In `tests/unit/test_pieces_population.py`/`tests/unit/test_raster_grid_loader.py`: `test_people_share_is_a_fraction_of_pixel_people` — a cell whose stored value differs from its pixel sum (e.g. rounded) still gets P(piece)/P(cell) ≤ 1, not clipped. In `tests/unit/test_custom_areas_loader.py`: the same for areas, and the tiling-adds-up test unchanged. Legacy guards (must pass untouched): `tests/unit/test_city_weights.py` (border cells "whole"), `tests/unit/test_grid_cell_membership.py`, `tests/unit/test_grid_cell_area.py`.

- [ ] **Step 1:** Write the tests. **Step 2:** Run — FAIL. **Step 3:** Implement. **Step 4:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto`, `tests/integration/test_custom_areas_add_up.py` and `tests/contract/test_custom_areas_contract.py` on both backends — PASS. **Step 5:** Commit `fix(grid): people shares are a fraction of the cell's pixel people, resampled cells included (ADR 0021)`.

### Task 2: Identical areas overlap; one bounds gate; one legacy-points test

**Files:**
- `src/ghsci/loaders/builtins/custom_areas.py` (`_file_overlaps`): right after `if i >= j: continue` (~131), a pair with `shapely.equals(shapes[i], shapes[j])` is an overlap, before the polygonal/width computation (identical areas cannot be told apart by geometry, so the seeded draw would depend on row order). Record the rule in the `_file_overlaps` docstring (~122-125), the `FILE_OVERLAPS_ATTRIBUTE` docstring (`_custom_area_shares.py:~22-31`), ADR 0021 (~88-90), `docs/architecture/specs/loaders/custom_areas.md` (~97-100) and `docs/architecture/11_INDICATOR_CATALOG.md` (~134). Test in `tests/unit/test_custom_areas_loader.py`: `test_identical_areas_make_the_file_overlap` (two identical thin boxes, mean width < 10 m → True).
- `src/ghsci/indicators/builtins/_spatial_ops.py` (`one_owner` docstring): identical candidates are interchangeable; custom-area files with identical areas never reach the draw. Add `legacy_point_predicates(ctx) -> bool` next to `lattice_cell_bounds` (~85); both grid kernels in `city_profile.py` (~459, ~613) call it.
- `src/ghsci/indicators/_result_writer.py`: `bounds_gate(values: np.ndarray, spec, valued: np.ndarray) -> tuple[np.ndarray, np.ndarray]` (snapped values, out-of-bounds mask already ANDed with `valued`) and `bounds_gate_value(value, spec) -> tuple[float | None, bool]` (None → (None, False)); `snap_to_bounds` stays as the array primitive they call. `to_persisted_batch`, `iter_persisted_rows`, `intermediate_values` and `_values_digest.py`'s `_batch_columns` and `_row_columns` use them and nothing else repeats snap-then-flag. Remove `snapped_value` and `is_out_of_bounds` (and from `__all__` ~510-514 and the import in `_values_digest.py` ~38-41). Test in `tests/unit/test_result_writer_bounds.py`: `test_bounds_gate_matches_snap_then_flag`; existing bound and digest tests pass unchanged.

- [ ] **Step 1:** Write the tests. **Step 2:** Run — FAIL. **Step 3:** Implement. **Step 4:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and the aggregate-by-parent and custom-areas contract tests on both backends — PASS. **Step 5:** Two commits: `fix(custom-areas): identical areas make a file overlap` and `refactor(indicators): one bounds gate; one legacy-points test`.

### Task 3: Restore defaults keeps an upload's grid

**Files:**
- Create `svelte/src/lib/stores/project/population.ts` with `populationIsUpload(source) -> boolean` = `hasText(source.params.source_path) && !source.params.fetch` (an upload preset with no file yet is not an upload: it restores to the defaults). `PopulationSourceEditor.svelte` (~55-61, the `sourceMode` reconcile) and `restoreDefaultSettings` both use it; `readiness.ts` (~146-152) keeps its own readiness question (a different predicate on purpose: "is a ready GHS-POP upload") — leave it.
- `svelte/src/lib/stores/project/defaults.ts` (`restoreDefaultSettings` ~177, doc comment ~173-176): when `populationIsUpload(cfg.sources.population)`, keep `cfg.aggregation` and `cfg.methodology`; otherwise set the defaults as today.
- `svelte/messages/en.json` and `es.json`: `general_defaults_description` (~291 / es) adds "A project whose population raster is an upload keeps its grid and method." (Spanish equivalent); `general_defaults_confirm_description` (~289 / ~240) changes "Every analysis option returns to its default" to say the same exception; `es.review.json` (~215) marks both "draft".
- Tests: new `svelte/src/lib/stores/project/defaults.test.ts` — restore on an upload project keeps grid and methodology; on a fetched-preset project and on an upload preset with no file it moves to the defaults; `populationIsUpload` truth table.

- [ ] **Step 1:** Write the tests. **Step 2:** `cd svelte && npm test -- defaults` — FAIL. **Step 3:** Implement. **Step 4:** `npm test -- defaults`, `npm test -- Population` and `npm run check` — PASS. **Step 5:** Commit `fix(settings): restoring defaults keeps an uploaded raster's grid`.

### Task 4: The record

**Files:**
- Legacy parity wording with the snap exception (owner decision 1): `docs/adr/0021-one-cell-transfer-rule.md:~123` (cross-reference decision 6), `src/ghsci/indicators/methodology.py:~25` (module docstring sentence on `legacy_v4_16`), `docs/architecture/METHODOLOGY_DECISIONS.md:~1737`.
- `docs/architecture/specs/loaders/raster_grid.md` (attribute table ~186) and `docs/architecture/LOADER_CONFIGURATION.md` (~160): `population_share_basis` — `"area"` (cells are the native source pixels: the area fraction is the share) and `"pixels"` (multi-pixel cells, resampled ones included: P(cell ∩ boundary) ÷ P(cell) on the source pixels), its producers (the canonical/metric strategies, the resample restamp in `derive_columnar`) and that `CustomAreasLoader` reads it. ADR 0021 Decision 1: state owner decision 3 (the denominator).
- `src/ghsci/indicators/builtins/custom_areas.py` module docstring (~11-20): the people share is the stored share under "share", planar under "whole"; list every family the module registers; drop the copied `_percent` comment in `compute_area_green_cover`.
- `tests/integration/test_destination_summaries_worker.py` (~133-136): the comment names `grid_point_ownership`. `tests/unit/test_city_profile_destinations.py` (~27, ~45): drop the dead `rule is None` branch; `_run(rule: str)`.
- `CHANGELOG.md`: GHSCI-method projects on the Standard grid (`legacy_grid`) or with `resample_m`: border-cell people shares, so `region_population` and the population-weighted region means, now come from the source pixels; every multi-pixel cell's share is P(cell ∩ boundary) ÷ P(cell) on the pixels; legacy GHSCI 4.16 figures do not move. Identical areas make a file overlap. Restoring defaults keeps an uploaded raster's grid.

- [ ] **Step 1:** Edit. **Step 2:** `uv run pytest tests/unit/test_loader_spec_parity.py tests/unit/test_city_profile_destinations.py -q` — PASS. **Step 3:** Commit `docs: snap exception to legacy parity; population_share_basis; module docs`.
