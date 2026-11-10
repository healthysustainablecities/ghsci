# Review Round 4 Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Fix the 3 minor findings of the fourth independent review (9e4ceb5 vs main 4b42909). No owner decision needed.

## Global Constraints
- No change to any computed value except tie order for geometries written differently (rotated/reoriented rings, other byte order). No attribution lines. `uv run pytest`.

### Task 1: Tie-break keyed on the normalised geometry; two doc lines

**Files:**
- `src/ghsci/indicators/builtins/_spatial_ops.py` (`one_owner`, ~181): the candidate sort key uses `shapely.to_wkb(shapely.normalize(polygon), byte_order=1)` (normalised, little-endian) in both the hash and the tie-break bytes; docstring states it. Same change in the loop reference inside `tests/unit/test_one_owner.py`. New test `test_tie_break_ignores_ring_start_and_direction`: two adjacent squares, one built with a rotated/reversed ring; 200 edge points assigned identically to the same squares written canonically.
- `docs/architecture/specs/loaders/raster_grid.md:~196` (`population_share_basis` row): `"area"` when a cell is one native source pixel (the canonical grid at a pixel-congruent level, or `raster_pixels` without `resample_m`); `"pixels"` for every multi-pixel cell (coarser and off-frame canonical levels, metric_regular, and the resampled restamp).
- `docs/architecture/05_DATA_PIPELINE.md:~725` (`LoaderSpec` reference block): add `optional_upstream_loaders  list[str] = []` with a comment pointing to `dag.upstream_roles`, and under validation: the two lists are disjoint and neither names the loader itself (`_upstreams_consistency`, `LoaderDefinitionError`).

- [ ] Test first (RED), implement, `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` and `tests/integration/test_custom_areas_add_up.py` on both backends (PASS), commit `fix(indicators): tie order follows the shape, not how it is written; doc fixes`.
