# 9. Canonical grain ladder — `g1` at 200 / 500 / 1000 m

- **Status:** Accepted — 2026-09-03.
- **Deciders:** Rossano (owner)
- **Extends:** ADR 0002 (Phase 0 decision record for `g1`). This addendum
  discharges 0002's *deferred grains* gate; it changes nothing about
  `g1_mollweide_100m`.

## Decision

Register three coarser members of the `g1` Mollweide family, same CRS
(ESRI:54009) and origin (0, 0) as the 100 m lattice:

| registry name | cell | k vs 100 m | k vs GHS-POP pixel |
|---|---|---|---|
| `g1_mollweide_200m` | 200 m | 2 | 2 |
| `g1_mollweide_500m` | 500 m | 5 | 5 |
| `g1_mollweide_1000m` | 1000 m | 10 | 10 |

ADR 0002's nesting rule is honoured by construction: shared origin + integer
multiples means every coarse cell is an exact k×k block of 100 m cells and of
GHS-POP source pixels. 250 m and 300 m remain rejected (0002 L139–144: grains
must nest in the source pixel).

**Naming:** `g1` now reads as the *Mollweide family*; the grain lives in the
suffix. Each name still mints its own `grid_id` (geometry-hashed), so identity
is unambiguous regardless of the prose reading.

## Evidence (0002 required "measured before use")

- Aligned exactness at k ∈ {2, 5, 10} was already pinned in Phase 0
  (`tests/unit/test_phase0_grid_decision_record.py::test_aligned_block_sum_is_exact_per_cell`),
  recorded there as pre-validation of exactly these grains.
- This change adds full-`derive` tests per grain
  (`tests/unit/test_raster_grid_canonical.py`): aligned block-sum on a
  Mollweide source is **exact**; the off-frame (4326 source) path conserves
  within the pinned `RTOL_OFF_FRAME = 1e-7` — off-frame is coverage-fraction
  allocation, exactness is not claimed there.
- A `performance`-marked bench parametrized over the grains verifies cell
  counts scale ~1/k² and records write throughput at each grain.

## Consequences and non-changes

- The allocator needed no changes: `congruence()` is general in k and
  `_allocate_aligned` derives block shape from the measured ratio.
- `AUDIT_ZONE_CELLS = 100` (conservation audit blocking) is grain-relative by
  design: audit zones are 10/20/50/100 km at 100/200/500/1000 m — still valid
  scoping, deliberately unchanged.
- The registry stays append-only; `GET /api/v1/catalog/grids` (added with this
  ADR) is the single source of truth the UI's resolution selector renders from.
- Cells carry no parent/child links: switching grain is a re-prep, not a
  server-side roll-up. Hierarchical roll-up over the exact nesting is future
  work, deliberately out of scope here.
- Also out of scope: continental grains (0002 phases 3–5), density semantics
  (`value_semantics="count"` only), any change to `g1_mollweide_100m`.

## Addendum — every 100 m step (2026-10-12)

**Decision (Rossano):** the ladder gains `g1_mollweide_300m`, `400m`, `600m`,
`700m`, `800m` and `900m`, so Settings › Aggregation › Custom offers every 100 m
step from 100 m to 1 km. Same CRS and origin; nothing registered before changes.

**Why it is allowed.** ADR 0002's nesting rule asks that a grain be a whole number
of GHS-POP pixels (`congruence()` needs an integer ratio); every multiple of 100 m
is (k = 3, 4, 6, 7, 8, 9). The "250 m and 300 m remain rejected" line above was
wrong about 300 m: only 250 m (k = 2.5) breaks the rule, and it stays rejected.

**Evidence.** The per-grain gates in `tests/unit/test_raster_grid_canonical.py`
(aligned block-sum exact against rasterio's window read; off-frame within
tolerance of the 100 m run) now run over every registered grain, and a 250 m
grain fails the aligned gate.
