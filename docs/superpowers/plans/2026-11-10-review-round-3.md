# Review Round 3 Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 5 minor findings of the third independent review of branch `design/one-cell-transfer-rule` (3cf02c3 vs main 4b42909).

**Architecture:** No rule changes. The z-score twins are built through one explicit spec helper instead of a fake region rollup; names stop contradicting behaviour; the frontend's "is an upload" test mirrors the backend (an explicit file wins over a fetch); two doc sentences are corrected.

**Tech Stack:** Python 3, pytest, Svelte 5 + TypeScript, vitest.

**Spec:** `docs/adr/0021-one-cell-transfer-rule.md`. No owner decision needed in this round.

## Global Constraints

- No change to any computed value. Indicator slugs, names, descriptions, units and bounds of every existing spec stay identical (the rollup catalog baseline must not change in Task 1).
- One implementation per rule; remove what becomes dead; no attribution lines.
- `uv run pytest`; Svelte: `cd svelte && npm test -- <pattern>` and `npm run check`.

## Review Focus

1. The three area z-score twins keep their slugs, names, descriptions, `output_of` and bounds exactly (rollup baseline unchanged).
2. A draft with both `source_path` and `fetch`: "Restore defaults" keeps its grid (Task 2).

---

### Task 1: One weighted-spec helper; names that match behaviour

**Files:**
- `src/ghsci/indicators/builtins/custom_areas.py`: extract from `_build_weighted` (~346) a helper `_weighted_spec(*, slug, base_slug, output_of, name, description, unit, category, valid_min, valid_max) -> dict[str, Any]` that holds the constants (version "1", `computation_kind` "composite", `result_grain` "custom_area", `value_type` "numeric", `aggregation_method` "weighted_mean", and the 5-input dict `value`/`people`/`areas`/`cells`/`network`); `slug` is the final area slug — callers pass `area_slug(rollup.slug)` and `area_slug(f"pop_z_{z.base_slug}")`; the helper never calls `area_slug`. `_build_weighted` (Rollup rows) and `_build_z_weighted` (~394-416; `unit="z_score"`, `valid_min=None`, `valid_max=None`) both call it and still return `(spec, kernel)` with `_weighted_mean` and `_z_weighted_mean` respectively — no fake `Rollup`, no patching of the returned spec. Rename the kernel-side `_cell_shares` (~202) to `_read_cell_shares` (it reads stored shares; the loader's `_cell_shares` computes them): call sites ~320, ~686, ~721, and the import plus every use in `tests/unit/test_custom_area_kernels.py` (line ~23 and ~20 call sites).
- `tests/unit/test_custom_area_kernels.py` (~200): rename `test_whole_border_cells_are_a_region_rule_and_areas_ignore_it` to `test_whole_gives_areas_the_planar_share` (assertions unchanged unless they contradict the name — then report).
- `git mv tests/unit/test_point_owners.py tests/unit/test_one_owner.py`.
- Verification: `uv run pytest tests/unit/test_rollup_catalog_snapshot.py -q` (compares the registry with the baseline) passes, and `git diff --exit-code tests/unit/rollup_catalog_baseline.json` shows nothing. Never run the snapshot file directly (it rewrites the baseline).

- [ ] **Step 1:** Implement. **Step 2:** Run the baseline check above — no diff; fast loop `uv run pytest tests/unit/test_custom_area_kernels.py tests/unit/test_one_owner.py tests/unit/test_rollup_catalog_snapshot.py -q`. **Step 3:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` — PASS. **Step 4:** Commit `refactor(custom-areas): one weighted-spec helper; names that match behaviour`.

### Task 2: An explicit file is an upload, as the backend reads it

**Files:**
- `svelte/src/lib/stores/project/population.ts` (`populationIsUpload` ~10): `hasText(source.params.source_path)`, ignoring `fetch` — the backend's rule (`RasterGridLoader.resolve_runtime_params`, `src/ghsci/loaders/builtins/raster_grid.py:~722-725`, drops `fetch` when `source_path` is set). Docstring (~7-8): "A stored file; an explicit file wins over a fetch, as in the backend."
- `svelte/src/lib/components/population/PopulationSourceEditor.svelte` (~57-62, mode detection): check `populationIsUpload` FIRST, before the provider checks, so a stored file with a provider fetch shows 'upload' — the editor then agrees with the backend and with restore. Test in the editor's test file: a draft with `source_path` and a ghsl `fetch` shows upload mode.
- `svelte/src/lib/stores/project/defaults.test.ts`: the "a fetch alongside a path" case expects `true`; add a restore test for that draft (keeps grid and method).
- Check `PopulationSourceEditor.svelte`'s mode detection still behaves (it uses the predicate after its provider checks): run its tests.
- `CHANGELOG.md:~13`: replace "The population editor now treats a blank path, or a path alongside a non-provider fetch, as not an upload." with "The population editor and restore treat a stored path as an upload even alongside a fetch (the file wins, as in the backend); a blank path is not."

- [ ] **Step 1:** Flip the test, add the restore test and the editor test. **Step 2:** `npm test -- defaults` and `npm test -- Population` — FAIL (the flipped case, the restore test and the editor test are the expected red). **Step 3:** Implement. **Step 4:** `npm test -- defaults`, `npm test -- Population`, `npm run check` — PASS. **Step 5:** Commit `fix(settings): an explicit file is an upload, as the backend reads it`.

### Task 3: Two doc sentences

**Files:**
- `docs/architecture/11_INDICATOR_CATALOG.md:~134`: destination counts of a non-overlapping file add up to the city under every methodology; intersection counts only under the GHSCI method (`region_intersections="inside"`), because legacy GHSCI 4.16 counts the city's intersections over every touching cell (`touching_cells`).
- `docs/adr/0021-one-cell-transfer-rule.md:~141-144`: migrations `global/0004` and Postgres `0025` pin every draft that has no `methodology` key to `legacy_v4_16`, and every draft with no `aggregation` key and no pre-`aggregation` `population` grid keys to `legacy_grid` (a key that is present, even null, is left alone), so the new default reaches only new projects; `global/0003` / Postgres `0018` had pinned earlier keyless drafts to `legacy_v0` on `canonical`.
- ADR 0021 lines ~51 and ~234: `_cell_shares` → `loaders/builtins/custom_areas._cell_shares` (both mean the loader's computation); no ADR line names `_read_cell_shares` unless line ~230 is changed to name it. Code docstrings `src/ghsci/loaders/builtins/_grid_allocation.py:~560, ~619`: qualify `custom_areas._cell_shares` as `loaders.builtins.custom_areas._cell_shares`.

- [ ] **Step 1:** Edit (verify each against the SQL and code). **Step 2:** Re-read each edited sentence against the SQL/code it cites; `uv run pytest tests/unit -q -p no:cacheprovider -n auto` (a docstring changed) — PASS. **Step 3:** Commit `docs: what adds up per methodology; what the migrations pin`.
