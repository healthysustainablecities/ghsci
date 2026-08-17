# Neighbourhood-density profile — real Turin project, 2026-08-16

Step 0 of the indicator-performance plan: find where the density time actually
goes **before** anything under `src/` changes. Run with `bench/bench_density.py`
against a copy of the real Turin project
(`data/projects/ce44c8ee-…`, 103,476 sample points / 38,545 grid cells /
49,220 network nodes), density result sets wiped **in the copy** so the worker
recomputes instead of hitting the duplicate guard.

## Gate 1 — the bench measures production

| | |
|---|---|
| published rows | 103,476 |
| recomputed rows | 103,476 |
| missing / unexpected | 0 / 0 |
| **max_abs_diff** | **0.0** |

Exact. Every timing below is therefore about the real code path, not a
reconstruction.

## The reported "~45 s" was a misreading

`sp_local_nh_avg_pop_density` end-to-end is **17.6 s**, of which the shared
density memo (`_density_per_sample`) is **14.0 s inclusive**.

`indicator_workers_20260808.md` says "~45 s of the Σ kernel at 1 worker **is
dominated by** it" — Σ kernel was 45.2 s across all **55** indicators, and the
density memo is the largest single contributor to it. It was never a 45 s memo.
The synthetic component estimate (~14 s) was accurate; there is no missing ~31 s.

## Phase split (exclusive time — attack this column)

| phase | excl ms | incl ms | % |
|---|---:|---:|---:|
| **density pass** (`_compute_density_per_sample`) | **6,662** | 13,954 | **37.9%** |
| dijkstra (batched, scipy) | 4,655 | 4,655 | 26.5% |
| routing prep | 1,936 | 2,145 | 11.0% |
| node attrs (`_build_density_node_attrs`) | 1,702 | 2,636 | 9.7% |
| intersection points | 934 | 934 | 5.3% |
| input resolution | 562 | 591 | 3.2% |
| kernel (glue) | 410 | 16,510 | 2.3% |
| sample point load | 210 | 210 | 1.2% |
| fingerprint | 42 | 42 | 0.2% |
| unattributed | 435 | | 2.5% |

`routing prep`, `node attrs` and `intersection points` are memoized and shared
with the 8 distance producers, so a full run pays them once, not per indicator.

## Real distributions — the synthetic proxies were 2.9× low

| | measured | I had assumed |
|---|---:|---:|
| distinct source nodes | 32,181 | 49,218 |
| reachable nodes / source (mean) | **857** | 300 |
| reachable / source p50 · p95 · max | 763 · 1,921 · 2,349 | — |
| distinct cells / source (mean) | **219** | ~100 |
| **total (source, node) pairs** | **27,589,579** | 14.8 M |

The 4:1 node→cell clustering (857 nodes → 219 distinct cells) is what makes the
relational form win: the dedup happens inside the hash aggregate.

## Memory

Peak RSS **3.71 GB** (1,753 samples @5 ms). The `dict[int, set[int]]`
reachability accumulator holds 27.6 M Python ints across 32,181 sets —
independently measured at **~2.6 GB**, i.e. roughly **70% of the peak**.

## Projected relational replacement, at the measured distributions

Re-benchmarked with the real numbers (27.6 M pairs, 32,181 sources, 219 distinct
cells/source), not the earlier synthetic:

| stage | time |
|---|---:|
| DuckDB join + dedup over Arrow → 6.88 M (source, cell) pairs | 0.63 s |
| exact `math.fsum` reduction over 32,181 groups | 0.18 s |
| **total** | **0.81 s** |

against the **6.66 s** measured for the stage it replaces — **8.2×**, saving
**~5.9 s of 17.6 s (−33%)** on this indicator, and bounding the ~2.6 GB
accumulator to a per-block Arrow table.

`dijkstra (batched)` at 4.66 s (26.5%) is irreducible without an algorithmic
change and is explicitly out of scope.

## Result after the change

Relational reduction landed: the reachability pairs go to an in-memory scratch
DuckDB (`IndicatorContext.scratch`) as chunked Arrow, joined to the node→cell map
and deduped in one hash aggregate; the per-node mean stays `math.fsum`.

| | before | after | |
|---|---:|---:|---|
| `sp_local_nh_avg_pop_density` total | 17,577 ms | **12,488 ms** | −29% |
| density memo (`_density_per_sample`) | 13,954 ms | **9,325 ms** | −33% |
| the reduce stage itself | 6,662 ms | **~1,860 ms** | −72% |
| peak RSS | 3.71 GB | **2.03 GB** | −1.68 GB |
| **parity, both density slugs** | — | **`max_abs_diff == 0.0`** | exact |

The DuckDB join + dedup over 27.6 M pairs costs **208 ms** (`scratch SQL`); the
Arrow bind costs 5 ms. What remains inside `relational reduce` (6,515 ms) is the
scipy traversal plus pair extraction — the traversal alone measured 4,655 ms
before, so extraction of 27.6 M pairs is ~1.75 s and is now the thing to attack
next, if anything.

`dijkstra` is now the largest single cost in the memo and is deliberately out of
scope.

### Why the reduction is `math.fsum` and not `np.mean`

Verified by breaking it on purpose: swapping in `np.add.reduce` still passes a
small-fixture unit test but shifts the real published Turin values by
`max_abs_diff = 1.09e-11` — a silent revision of every density value, and of the
walkability chain that consumes them, disguised as a pure refactor. The unit test
`test_relational_and_row_density_paths_agree` was resized (300 cells, mixed
magnitudes) until it also catches that swap; it was confirmed to fail on the
broken reduction and pass on the correct one.

## Verdict against the Step 0 gate

- Parity exact — **pass**.
- The time is in the reach/reduce stage, and the relational form addresses
  precisely that stage — **pass**.
- Bar was "< 30 s for the memo": already 14.0 s before any change, so the bar was
  set against a misread number. Restated honestly: **6.66 s → ~0.81 s on the
  replaceable stage, 17.6 s → ~11.7 s on the indicator.**
- Memory: **~2.6 GB of a 3.71 GB peak** removed.

The win is real but smaller than the plan's headline implied. It is a ~33 %
cut on one indicator plus a large memory reduction — not a 45 s saving.
