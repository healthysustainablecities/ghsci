# Loader hardening: implementation and local evidence

> Historical record (2026-10-29). The harness it cites (`tests/perf/prep_replay.py`) now lives in git history only.

PR: [#845](https://github.com/healthysustainablecities/ghsci/pull/845).
Baseline: `0be98035176c2fe1b6dc2db441f2802c1b7e2deb`.
Measurement candidate: `9520a698` (before the pinned-clip fallback correction).
The follow-up changes only fallback selection and its tests, not scientific
methods. These measurements are not a final-head deployment certificate.

## Scope and deployment

The implementation covers identity completeness, declared-output recovery,
cache-disable behavior, decorator/DAG contracts, shared manifest/applied-row
ownership, raster recipe consolidation, runner lifecycle separation, GTFS time
reuse, bounded semantic-digest memoization and streaming GHSL extraction. No
dependencies/frameworks, applied-migration edits, database resets or scientific
defaults were added. See [runtime contract](../../docs/architecture/LOADER_RUNTIME.md).

Shared identity edits intentionally rekey all eight builtin loaders; computational
library identity can also invalidate indicators. Integrate once and budget one
first-activation rebuild. Old manifests rebuild once. The DuckDB model import
remains a compatibility re-export; malformed authored loaders fail earlier.

## Local correctness checks

- Tier 1–3, both engines, required Postgres: **6,309 passed**, 14 legitimate
  platform/adapter skips, 110 subtests. Scaling-marked tests were excluded;
  unrelated user-owned untracked tests were excluded from this final PR run.
- Focused integration/e2e: **57 passed**. CI subsequently found an evicted-raw /
  usable-pinned-clip regression and a migration-list assertion. Both reproduced
  locally, then **49 focused tests passed** after correction. Only damaged
  declared output proof forces file-cache rebuilding; other fallbacks preserve
  pinned-source cache policy.
- Additional tests cover file-framing ambiguity, packaged resources and preset
  names, missing directories, malformed hooks/empty fingerprints, generator DAGs,
  cache disable, manifest versions, member loss/size/hash corruption, real network
  file consumption, GTFS duplicate indices/overflow/endpoints, bounded archive
  reads/cancellation, and bounded source-digest eviction.
- A real builder process is killed while staging. The previous complete
  generation remains readable; the real lease-expiry predicate permits recovery.
  This is one crash boundary, not the complete process-kill matrix.
- Strict mypy covers **476 source files**; eight import contracts and the runner
  complexity gate pass. Historical migration checksums are unchanged; each new
  migration adds exactly one ledger entry.
- The unchanged workflow UI file passes **22/22 locally**. Its first CI run timed
  out in one test at 15 seconds (1,101 others passed). No frontend behavior or
  timeout was changed; a local pass alone does not establish the CI timeout cause.

## Three-pair Las Palmas production-loader replays

Same local machine/libraries, fresh process per trial, baseline then candidate.
The existing production runner/resolver and both real adapters are used. Other
checks and London work overlapped: cold-run comparisons are inconclusive.
Times are seconds, median [min, max]. No tolerance was introduced for parity.

| Engine / scenario | Baseline | Candidate |
|---|---:|---:|
| DuckDB cold | 24.792 [21.863, 26.604] | 22.280 [18.823, 31.775] |
| DuckDB same-process no-op | .0316 [.0259, .0874] | .0241 [.0240, .0605] |
| DuckDB changed GTFS window | 3.748 [3.511, 4.292] | 1.696 [1.689, 2.720] |
| Postgres cold | 27.477 [26.816, 30.219] | 24.274 [22.327, 36.262] |
| Postgres same-process no-op | .0257 [.0219, .0260] | .0261 [.0225, .0270] |
| Postgres changed GTFS window | 3.904 [3.869, 3.912] | 2.074 [2.039, 2.088] |

The changed-GTFS gain exceeds observed trial spread. Do not extrapolate it to a
London project without GTFS, or claim a significant cold/no-op improvement here.

Persisted comparisons match **41,924 features, 10,832 observations, 30,886
relationships, 10,831 lineage entries**: all three DuckDB final trial states and
one supplementary Postgres cold/no-op/changed-window replay. Geometry bytes,
values, nulls, flags, attributes, relationships and lineage match exactly.
Three network locations (`nodes_path`, `edges_path`, `prepared_osm.path`) are
compared by exact file SHA-256 instead of different isolated trial-root names.
Generated IDs/timestamps are not compared across independent projects; Postgres
no-op preserves every current feature/observation/relationship ID within each run.

Separately, three paired complete-feed computations take **3.498 → 1.690 s**
median. All six 817-record outputs have SHA-256:
`6f140cc18c182d3a260dfe0465489d91e8b67d4c023471691856e7c85dd39eb2`.
Fresh-worker eight-loader identities take **3.760 → 2.174 s** median. The current
closure contains 191 files / 2,556,537 source bytes; memoization admits at most
256 entries and keys on actual bytes, never path/mtime alone.

## London Postgres replay and upgrade

Both versions successfully replayed an isolated clone. Current logical records
match: **1,873,323 features, 195,993 observations, 1,764,331 relationships**.
The standard parity helper uses geometry MD5; a supplementary bounded streaming
comparison also found zero differences in **all 1,873,323 raw geometry byte
strings** and **195,992 lineage entries**. No numeric rounding/tolerance was used.

Baseline/candidate dispatch took **769.341 / 550.259 s**, but this is **not a speed
claim**: OSM source acquisition was approximately 301 / 1 s, and IO/load differed.
Actual inserts/retirements match between versions:

| Current-run writes | Inserted | Retired |
|---|---:|---:|
| Feature | 1,800,640 | 1,809,269 |
| Observation | 195,992 | 195,992 |
| Relationship | 1,764,331 | 1,773,092 |
| Observation lineage | 195,992 | — |

A supplementary fresh-worker no-op takes **5.722 / 2.977 s**, both with zero
canonical inserts, retirements or lineage writes. This is one diagnostic pair,
not a three-trial certificate. Clone/fixture validation/prefetch time is outside
dispatch timing. Seed configuration place resolution is pinned by OSM identity,
but a frozen geocoder-response campaign has not been completed.

## Reproduction and evidence limitations

`tests/perf/prep_replay.py` requires an explicit isolated `--data-root`, a new
`ghsci_loader_bench_*` database name and `--fixture-manifest`. The JSON manifest
contains `project_id` and `files` entries with relative `path`, `size_bytes` and
`sha256`. Payload preflight precedes database/catalog writes. It does not yet
prove that the manifest enumerates every dependency in a project's seed.
SQLite snapshots use the backup API; the harness never drops an existing DB.

The local raw reports, logs, supplementary parity helper and isolated inputs are
retained at `/private/tmp/ghsci-loaders-impl.2ADJwb`. Original user databases/cache
were not reset. Only completed disposable no-op DB clones were removed, with
reports retained; they can be recreated from retained full-run clones.

Remaining release gates: final-head green CI; controlled three-pair metropolitan
cold/no-op/one-change matrix on both engines with frozen source/geocoder responses;
complete stage-specific kill/restart/cancellation matrix; real pinned GHSL tile
RSS/throughput evidence; full process-tree/DB memory and IO/download counters.
Unsupported counters are unavailable, not zero. No valid Mexico City fixture was
available. The two-new-loader scaffold comparison has not been completed.

The implementation must not be described as a completed metropolitan or commercial
deployment certificate while these gates remain open.
