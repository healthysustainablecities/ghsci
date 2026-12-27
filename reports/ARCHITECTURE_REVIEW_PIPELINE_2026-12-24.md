# GHSCI pipeline architecture review

Reviewed 24 December 2026. Updated through local integration of `3772b6e21` on 26 December. This roadmap supersedes the original publication rollout.

## Decision and delivery order

**Map continuity is complete.** The [immutable map publication proposal](../docs/superpowers/plans/2026-12-24-immutable-indicator-publication.md) is closed. Keep one scientific pipeline, two analytical adapters and the existing SQLite workflow ledger. The browser now holds a previous, credited result only under the documented conditions. This change improves continuity during recomputation. It does not accelerate the worker.

**Next recommendation** — correct saved-city snapshot behavior first. A missing provenance entry can raise an exception and a quality-only change can be reported as identical. Both are small, independently testable problems with direct consequences for users interpreting results.

| Order | Remaining work | First decision or stopping point |
|---|---|---|
| 1 · P0 | Snapshot correctness and reproducibility | Fix the two confirmed cases. Verify both editions before extending comparison or replay metadata. |
| 2 · P0 | Off-host restore and retention | Prove recovery without the source disk. Only add inventory or retention machinery where that exercise finds a gap. |
| 3 · P1 | Cold-run performance | Trace acquisition and compute on a pinned metro case. Optimize the largest measured delay and repeat the same workload. |
| 4 · Conditional | Observation snapshot writes | The scale investigation is complete. Only prototype reuse if real publication timings show recurring cost. |
| 5 · Conditional | Reuse logic and scheduling | Consolidate duplicated decisions if that removes code or measurements show contention. Keep current runtime reuse authoritative. |

No remaining item depends on creating immutable map revisions. This integration ends with the map work and the updated plan. Each item can stop after its first test or measurement. Adopt a library or framework only if a paired trial shows a material performance or reliability benefit, or it removes more specialized code than it adds. No v1 compatibility work is planned.

## Current architecture

```mermaid
flowchart LR
    A[Draft and pinned settings] --> B[SQLite workflow and task ledger]
    B --> C[Local worker subprocess]
    C --> D[Source resolution and acquisition]
    D --> E[Curated features and grid inputs]
    E --> F[Indicator kernels and rollups]
    F --> G[Analytical result generation]
    E --> H[GeoTIFF and geometry serving files]
    G --> I[Values and GeoParquet serving files]
    G --> J[Project marker and workflow publication]
    J --> K[Map, report, export and snapshot readers]
    H --> K
    I --> K
```

The current foundations are worth keeping. Immutable project settings, subprocess isolation, runtime reuse with early cutoff, a shared indicator kernel contract, and backend conformance give the project a path to evolve incrementally. The recent GeoTIFF change is the template for a high-impact redesign. On the recorded Rome run, indicator time fell from about 395 s to 120 s, the heat step fell from 397 s to 125 s in the slice comparison, and all 5.65 million compared grid results matched in the full comparison. These are historical measurements under the recorded inputs and machine. [Grid-layer ADR and evidence](../docs/adr/0028-grid-values-are-stored-as-raster-files.md#what-was-measured) · [Runtime reuse ADR](../docs/adr/0016-runtime-keys-decide-the-asset-graph-explains.md)

## 1. Snapshot correctness and reproducibility

**Finding.** Published provenance can be absent, by design. Snapshot creation indexes it as mandatory. A direct check with valid publication links and missing provenance raised `KeyError('provenance')`. A second check compared equal numbers with quality changing from `ok` to `low_coverage`. The current comparison returned `identical` because it reads numeric values only. At larger scale it also loads both long result tables into memory before comparing, even though sample-point columns are read individually. Saved reruns already distinguish raw inputs that are kept from finished satellite layers, which they reuse. [Provenance publication](../src/ghsci/api/workflow_wiring.py#L344) · [Snapshot preconditions](../src/ghsci/api/city_snapshots.py#L228) · [Comparison](../src/ghsci/api/snapshot_compare.py#L151) · [Saved rerun ADR](../docs/adr/0033-running-a-saved-snapshot-again.md)

**Design.** Return the documented snapshot precondition response for an output with unavailable provenance. Compare each value's type and presence and its quality flag, with indicator-specific numeric tolerances where the methodology requires them. Use lattice coordinates for grid comparison and source or logical feature keys where they exist. Flag ambiguous geometric matches and use a spatial crosswalk for grid changes only when a scientifically meaningful transfer is defined. Stream comparisons by indicator or row group at metro scale. Report which indicators are added, removed, numerically changed, or changed in coverage or flags.

Make the run manifest carry structured replay capability. A saved output may support comparison, replay from standardized inputs, or raw-source replay depending on its retained members. Record source release, the effective settings and methodology, the code and dependency identity, grid identity, and per-input completeness. Capture these facts where work happens and seal them at publication. Current fail-open publishing can remain appropriate for live results when a provenance record is unavailable. The product should say that the result cannot be saved for verified replay in that case.

**Gate.** Keep the two reproduced cases as regression cases. Add changed coverage with equal numeric results, absent versus null, ambiguous match, and changed-grid comparisons to the qualification suite. Rerun a saved city with connectivity disabled and verify exactly which stages the archived inputs can replay.

Start with missing provenance in either phase and equal values with different flags. Require the existing snapshot-not-ready response and a non-identical comparison respectively. Verify that a valid snapshot still saves and reopens. Treat streaming comparison, new spatial matching and expanded replay metadata as follow-ups that need their own evidence.

## 2. Off-host restore and retention

**Finding.** GHSCI has off-host backup tooling and a restore drill. The drill gets grid files from restored database rows but discovers snapshot manifests to validate by scanning the live artifact directory. That checks the presence of expected files while the origin exists. It cannot independently establish which snapshots are recoverable when the origin disk is gone. A December 21 local operations plan also reported disabled production Postgres backup timers at the time. Current timer state and off-host recoverability were outside this review. [Restore drill](../deploy/restore_drill.py#L791) · [Deployment guide](../docs/DEPLOY.md)

**Design.** Qualify the current backup first. Restore into an empty environment from the off-host repository and verify a city through the public read path. Then write a recovery inventory naming a consistent control-plane restore point, the analytical checkpoint, and all retained manifests and members. Store and verify that inventory off host. Model retention from references held by current publications and retained history, active jobs and readers, saved snapshots, and recovery inventories. Reconstructable caches can keep byte and age budgets. A sweep should delete a candidate only after its grace period and after confirming no root references it.

**Gate.** Complete a restore with the source directory unavailable. Reopen a city, render a grid tile, generate or open a report, and verify a saved snapshot and its inputs against their digests. Record achieved recovery point and recovery time. Test collection alongside an active run and a snapshot save. The archive size measured in the existing snapshot ADR ranges from 24 MB to 461 MB for its examples, so measure persistent growth and backup delay before increasing retention. [Saved-snapshot ADR](../docs/adr/0031-saved-snapshots-of-a-city.md)

Verify the deployed backup schedule and SQLite runtime before relying on them. Exercise a mismatched restore and missing artifacts on isolated copies. Record how operators detect the inconsistency. Do not change live retention or delete source data during the drill.

## 3. Shorten the cold critical path

**Finding.** The orchestrator overlaps a bounded set of downloads but visits transformations in serial topological order, waiting when the next listed task needs a download. An independent ready task can sit behind that wait. Imagery has its own concurrency and block cache already. A historical empty-cache Turin heat run took 607 s, with 265 s in Landsat, 59 s in season selection, 57 s in Sentinel-2 and 154 s in urban heat. Those timings predate current HEAD. They justify a fresh trace before changing provider or kernel code. [Loader loop](../src/ghsci/orchestration/orchestrator.py#L508) · [Imagery block cache](../src/ghsci/imagery/read.py#L197) · [Turin evidence](../docs/superpowers/reports/2026-12-10-urban-heat-slice-4-evidence.md#turin-budget-spec-68-legacy_open-empty-caches--607-s-over-by-7-s)

**Design.** Record task readiness, queue wait, remote discovery, transfer bytes and wait, decode and reprojection, kernel time, database write, and publication as distinct spans. Use the actual dependency graph to report the critical path and the cache outcome per task. Then prototype a ready queue that can start a different runnable action when acquisition stalls. Separate acquisition and derivation for the slowest provider path first. Checkpoint verified provider windows or standardized inputs using source revision and preparation settings. Give a retry a durable checkpoint to reuse. Budget per-provider concurrency and retry traffic, and keep a single writer per project while allowing safe acquisition or pure derivation to overlap. Cache sharing must follow source and owner scope. [Existing task timing](../src/ghsci/loaders/runner.py#L514) · [Worker memory and scratch admission](../src/ghsci/orchestration/resource_budget.py#L158)

**Gate.** On the same host and pinned inputs, measure cold run, warm rerun, GTFS-only edit, heat-only edit, and a failed acquisition retried after restart. Use Las Palmas for both-edition parity and a Rome- or Turin-size case for server cost. Use controlled network fixtures for repeatable comparisons and a separate real-provider sample for operational timing. Initial decision threshold for expanding the scheduler is at least 25% less cold critical-path time on the metro case, with unchanged scientific outputs and no increase beyond the agreed peak RSS or provider request budget. If the trace shows a single provider operation dominates, improve that operation first. The threshold is proposed.

## 4. Observation snapshot writes

The investigation confirmed repeated identical writes to `observations.parquet`. Forced synthetic rewrites on one host took the following median times. They include export, hashing and durable replacement. They exclude worker startup and grid decoding.

| Workload | PostgreSQL | DuckDB |
|---|---:|---:|
| One database row and 10,831 grid cells | 5.2 ms | 5.5 ms |
| One database row and 1.4 million grid cells | 372 ms | 382 ms |
| One million database rows and no grid | 2,401 ms | 139 ms |

The Las Palmas fixture resembles the first row. A trial digest of sorted database IDs alone cost 260 ms on PostgreSQL and 198 ms on DuckDB at one million rows. It misses other inputs and already costs more than DuckDB export in that case. Keep the existing writer. Check per-file manifest timings for recurring database-heavy workloads before considering any change.

If justified, compare the cost of proving equality against a full export. Cover inserts, updates, deletes, bulk writes, values, units, JSON, flags, grid identity, layer membership and digests, schema and writer version. A preparation ID alone is insufficient because indicators can write observations. Require unchanged decoded rows and a correct rebuild for damaged files. Stop if total publication time does not improve.

## 5. Simplify execution around the existing action cache

**Finding.** The system has semantic code identities, per-loader keys, indicator reuse keys and fallbacks, phase fingerprints, and an advisory impact graph. Each solves a different question, but input declarations and lookup logic span several modules. Dispatch and its in-process and subprocess assembly are also large enough that methodology and serving settings have to be threaded through separate constructions. Resource admission budgets every apply worker using one configured memory and scratch ceiling. This protects the host and makes cheap phases compete with expensive runs on the same terms. [Workflow assembly](../src/ghsci/workflow/phase_thunks.py#L125) · [Indicator key construction](../src/ghsci/indicators/_reuse_key.py#L59) · [Asset graph ADR](../docs/adr/0016-runtime-keys-decide-the-asset-graph-explains.md) · [Apply admission](../src/ghsci/orchestration/resource_budget.py#L187)

**Design.** Define one internal action description from the existing loader and indicator specs. Include settings projection, input revision references, execution identity, resource class, and output validation. Use its dependency definitions to derive execution edges and the UI preview. Preserve runtime reuse as the authority over cache hits. Return an explicit reason for miss, hit, repair or fallback from the same resolver that executes the decision. Build semantic code identities once per immutable release, with the current source-derived path for development and a qualification test proving equivalent invalidation. The current source hashing cache and startup warmup are already implemented, so measure the incremental benefit before shipping the release manifest. [Current code identity cache](../src/ghsci/_code_identity.py#L118) · [Current warmup](../src/ghsci/assets/impact.py#L103)

Use the same action description for bounded acquisition, heavy geospatial work, and lighter compute reservations. Keep the durable SQLite workflow on one host. Use a single local dispatch policy for both editions, with backend-specific write constraints. An external queue or multiple API workers becomes a separate decision if traces show the local capacity model is the limiting factor. For numerical optimization, profile the remaining row-to-array and export duplication costs before widening the columnar kernel contract. The grid-storage change and current pushdown paths already address much of the original overhead. [Indicator performance architecture](../docs/architecture/24_INDICATOR_PERFORMANCE.md) · [Single-host ADR](../docs/adr/0008-server-edition-first-cloud-compatible.md)

**Gate.** A seeded no-change run executes zero unchanged expensive kernels. A GTFS edit touches transit and its actual consumers. A loader that regenerates identical output leaves its consumers reusable. Concurrent small and metro jobs preserve the memory and scratch reserve, and API responses remain within a baseline-derived latency budget. Compare the worker and in-process paths with the same inputs and expected output manifest.

## Verification boundaries

The initial review reproduced both snapshot defects with temporary inputs. The integration review confirmed that [snapshot creation](../src/ghsci/api/city_snapshots.py#L245) still indexes provenance directly and [comparison](../src/ghsci/api/snapshot_compare.py#L75) reads numeric values. The [restore drill](../deploy/restore_drill.py#L808) still discovers manifests in the live directory. Current production backup health, a source-independent restore, metro timings and production export frequency remain unverified.

Integration verification at `3772b6e21` passed 1,757 Vitest tests, 27 script tests and 127 targeted backend tests with PostgreSQL required. The backend run emitted 17 existing raster transform deprecation warnings. The map evidence covers the [paired browser runs](map-continuity/results) and [ownership transfer](map-continuity/ownership.txt). It establishes behavior on a fixed walkability fixture. It does not certify every map type, report, export or production deployment.
