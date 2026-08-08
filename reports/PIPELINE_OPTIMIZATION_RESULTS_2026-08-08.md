# Turin pipeline optimization — results, 2026-08-08

Follow-up to `PERFORMANCE_REVIEW_PIPELINE_TURIN_2026-08-07.md`. Every open
recommendation was delivered as an independent, measured, gated commit on
`codex/pipeline-performance`; this report records the before/after per phase
and the final state against the review's targets. All measurements are the
same Turin project (103,473 sample points / 49,218 network nodes / 38,545
grid cells / 2.41 M result rows) on the same machine as the review.

## Headline

| Review target | Goal | Delivered |
|---|---|---|
| Unchanged workflow decision | < 5 s | **1.75 s** |
| Unchanged 55-indicator phase | < 2 s | **0.18 s** (zero kernels, zero input resolutions; per-task p50 5 ms, max 93 ms) |
| Warm Turin workflow (identical re-apply) | < 3 min | **≈ 40 s end-to-end**; data-preparation phase **2.82 s** |
| Warm worst case (code change invalidates everything) | — | **133 s end-to-end** (57 s loaders + 74 s full 55-indicator recompute, sequential workers, tiles overlapped) — final verification run at the branch tip |
| Cold Turin workflow | ≈ 3:30–4:30 | **≈ 5:30 measured fully cold** (data preparation 181.4 s + full 55-indicator compute ≈ 85 s + overlapped tile build), vs 7:09.5 at review time |

## Per-phase before/after

| Commit | Change | Measured result |
|---|---|---|
| `9c432bb` + `ef82591` | Durable phase telemetry, then split timers (resolve/source/cache/fetch/extract/standardize; persist map/arrow/insert; routing-prep and density wait/compute), bytes + cache-outcome counters, RSS sampling | Overhead < 0.1 %; every later phase's gate measured from `task_run_performance`; phases sum to task wall (pinned by e2e test) |
| `477fee0` (pre-existing) | Native osmium AOI extraction | 104.3 s → 1.7–1.9 s, exact parity (per its own benchmark report) |
| `1a8034d` | PMTiles off the critical path — built during the indicator phase, into the generation directory the map client fetches | Loader→indicator handoff **21.4 s → 1.04 s**; data-prep phase completes 0.17 s after its last loader; archives within 4 bytes of inline builds; failure stays non-fatal |
| `941162b` | Concurrent source prefetch (single-flight everywhere; loaders unchanged consumers) | Cold data preparation **181.4 s vs 227 s serially reconstructed from the same run's downloads (−20 %)**; population fetch fully hidden; row counts identical; no duplicate HTTP |
| `785866d` | Run-scoped shared input cache (single-flight, frozen payloads) | Σ resolve_inputs across 55 indicators **168.7 s → 36.6 s (−78 %)**; Σ DB lock wait 148.3 → 75.4 s; peak task RSS 5.56 → 3.41 GB; 95 hits / 25 misses — each shared projection loaded once |
| `c2988b6` | Shared accessibility preparation (one KDTree/decode/snap; private rustworkx copy per producer) | routing_prep over the 8 distance producers **57.4 s → 29.3 s** (8 builds → 1; ~43 s redundant CPU removed); exact distance parity; RSS 3.41 → 3.00 GB |
| `8a18a13` | **Fix**: frozen payloads must remain real dicts (`FrozenDict`) | Repaired both density producers + `sp_access_pt_any_score` (failed since the cache landed, hidden by phase-level aggregation); exact value parity vs last-good sets — 103,473/103,473 rows, max_abs_diff 0.0 on all three |
| `487debe` | Digest-based reuse check — the input fingerprint computed inside DuckDB, used as the persisted `input_fingerprint` | Unchanged 55-indicator phase **≈ 30–60 s → 0.18 s**; cached indicator p50 5 ms / max 93 ms; every mutation class proven to invalidate; scenario/undigestable shapes fall back to the full path |
| `155dfb7` | Loader true no-op reuse (durable output manifest, digest-validated rehydration) | Warm data-preparation phase **→ 2.82 s** with 8/8 loaders no-op; identical re-apply performs **zero canonical writes** — feature + relationship id digests byte-identical (obs/rel ids previously reissued wholesale) |
| `08b9218` | Indicator concurrency from measurement | Wall flat at 1/2/4/8 workers (83.9–86.7 s); default → **1**: same speed, −0.8 GB peak RSS vs 8, lock wait 314 s → 0. Resource-class scheduling deliberately not built — nothing for it to fix |

Deferred by decision: the density-kernel vectorization (review P8/#9). After
the sharing phases its remaining upside is ~15–20 s on full recomputes only,
against the highest float-parity risk of the roadmap; revisit if density
still dominates future workloads.

## Verification discipline

Two incidents shaped the gates and are worth keeping:

1. A run can aggregate `succeeded` while non-required indicator tasks
   failed. The `FrozenDict` regression shipped through two green-looking
   runs that way. Every verification run now requires **zero non-succeeded
   tasks**, and skipped kernels must be proven duplicate-guard hits.
2. Value-level parity is checked on three sentinel indicators
   (`sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`,
   `sp_access_pt_any_score`) by exact per-feature join against the previous
   good result sets on a copy of the project database — max_abs_diff must
   be 0.0. Both gates passed on every landed phase.

Known intentional behaviours, observed and left in place: the walkability
trio rewrites its own `walkability_z_reference` observation and therefore
recomputes each run (pre-existing self-invalidation, ~1 s); PMTiles rebuild
per data-preparation phase run (keyed by phase run id), fully overlapped
with indicator work.

## Suites

`make test-all` green at the final commit: 24 decorator / 1522 unit /
645 contract / 119 integration / 288 e2e (plus the schema baseline updated
for migration 0011). New permanent tests: telemetry reconciliation (e2e),
PMTiles overlap + failure isolation, prefetch single-flight ×3 sources,
input-cache single-flight + frozen-payload fingerprint parity, reuse-key
mutation contract matrix, loader no-op id-stability + corrupt-manifest
fallback.
