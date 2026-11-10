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
- `src/ghsci/indicators/builtins/custom_areas.py`: extract from `_build_weighted` a helper `_weighted_spec(*, slug, base_slug, output_of, name, description, unit, category, valid_min, valid_max) -> dict[str, Any]` (whatever fields `_build_weighted` sets today, passed explicitly); `_build_weighted` (Rollup rows) and `_build_z_weighted` (~394-416) both call it — no fake `Rollup`, no patching of the returned spec. Rename the kernel-side `_cell_shares` to `_read_cell_shares` (it reads stored shares; the loader's `_cell_shares` computes them) and update its call sites.
- `tests/unit/test_custom_area_kernels.py` (~200): rename `test_whole_border_cells_are_a_region_rule_and_areas_ignore_it` to `test_whole_gives_areas_the_planar_share` (assertions unchanged unless they contradict the name — then report).
- `git mv tests/unit/test_point_owners.py tests/unit/test_one_owner.py`.
- Verification: `uv run python tests/unit/test_rollup_catalog_snapshot.py` must leave `tests/unit/rollup_catalog_baseline.json` unchanged (`git diff --exit-code tests/unit/rollup_catalog_baseline.json`).

- [ ] **Step 1:** Implement. **Step 2:** Run the baseline check above — no diff. **Step 3:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` — PASS. **Step 4:** Commit `refactor(custom-areas): one weighted-spec helper; names that match behaviour`.

### Task 2: An explicit file is an upload, as the backend reads it

**Files:**
- `svelte/src/lib/stores/project/population.ts` (`populationIsUpload` ~10): `hasText(source.params.source_path)`, ignoring `fetch` — the backend's rule (`RasterGridLoader.resolve_runtime_params`, `src/ghsci/loaders/builtins/raster_grid.py:~722-725`, drops `fetch` when `source_path` is set). Docstring cites it.
- `svelte/src/lib/stores/project/defaults.test.ts`: the "a fetch alongside a path" case expects `true`; add a restore test for that draft (keeps grid and method).
- Check `PopulationSourceEditor.svelte`'s mode detection still behaves (it uses the predicate after its provider checks): run its tests.
- `CHANGELOG.md`: correct the round-2 line about the population editor — a path alongside a fetch is an upload (the file wins, as in the backend); a blank path is not.

- [ ] **Step 1:** Flip the test, add the restore test. **Step 2:** `npm test -- defaults` — FAIL. **Step 3:** Implement. **Step 4:** `npm test -- defaults`, `npm test -- Population`, `npm run check` — PASS. **Step 5:** Commit `fix(settings): an explicit file is an upload, as the backend reads it`.

### Task 3: Two doc sentences

**Files:**
- `docs/architecture/11_INDICATOR_CATALOG.md:~134`: destination counts of a non-overlapping file add up to the city under every methodology; intersection counts only under the GHSCI method (`region_intersections="inside"`), because legacy GHSCI 4.16 counts the city's intersections over every touching cell (`touching_cells`).
- `docs/adr/0021-one-cell-transfer-rule.md:~142-144`: migrations `global/0004` and Postgres `0025` pin every draft saved under the `legacy_v4_16` default (no `methodology` / `aggregation` key) to `legacy_v4_16` on `legacy_grid`, so the new default reaches only new projects; drafts from before that default were already pinned to `legacy_v0` on the canonical grid by `global/0003` / Postgres `0018`. Also qualify ADR references to `_cell_shares` with their module (loader: computes; kernels: `_read_cell_shares` reads).

- [ ] **Step 1:** Edit (verify each against the SQL and code). **Step 2:** `uv run pytest tests/unit/test_loader_spec_parity.py -q` — PASS. **Step 3:** Commit `docs: what adds up per methodology; what the migrations pin`.
