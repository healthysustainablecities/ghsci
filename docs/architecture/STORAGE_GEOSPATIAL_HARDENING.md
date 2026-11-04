# Storage and geospatial hardening; DuckDB 2.0 qualification

Date: 2026-10-29. Runtime decision on that date: retain the exact DuckDB 1.5.6
pin. [The 2.0.0 port](#duckdb-200-port) below supersedes it.
This is a working implementation/qualification record, not a replacement for
ADR 0007's two-edition architecture.

## Implementation boundaries

- SQLite continues to own control-plane state. Project analytics remain embedded
  DuckDB Spatial or server PostgreSQL/PostGIS behind the existing ports.
- PostgreSQL active transactions are owned by the pool instance and execution
  context. Independent backend instances cannot borrow each other's transaction.
  Same-instance savepoints and principal binding are unchanged.
- Scenario GeoJSON uses effective features, the layer's actual CRS, bbox filtering
  before limiting, and WGS84 output. Shared conversion lives in `storage/_geojson.py`;
  indexed baseline SQL remains engine-specific.
- GeoJSON enrichment uses the existing observation repository and scenario overlay,
  restricted to the selected page's IDs. Overrides, removals, nulls, inherited values
  and observations on scenario-added features follow the canonical rules. There is
  one query per distinct requested attribute, not one query per feature. This bounds
  observation materialization, not every database scan or scenario-delta read.
- `list_current_observations(feature_ids=...)` is an additive optional port argument.
  It filters baseline rows and relevant deltas before pagination; `[]` returns no
  rows. Existing calls keep their behavior.
- Row-write readbacks for features, observations and relationships include the
  project key. Observation lineage joins include both project and observation IDs.
  PostgreSQL CRS resolution is shared by row writes, columnar writes and tiles.
- Temporary spatial-session creation, extension loading and cleanup use the native
  serialization guard. Cached spatial is LOADed without INSTALL; a missing binary
  retains first-use installation for standalone compatibility. Other load failures
  propagate. Production should preinstall under the service account before serving
  work, including in the server edition, which also uses DuckDB for file artifacts.
- Temporary scans share the OSM reader's minimum working-set-per-thread policy.
  Sessions cap engine memory at 4 GiB or one quarter of the configured worker RSS
  budget, whichever is smaller; disabling that RSS budget retains the 4 GiB cap.
  Temporary-directory quotas use the existing worker scratch setting, and each
  session removes its own spill directory after closing. Callers can pass a scratch
  root and explicit deployment settings. Limits are per session, not a process-wide
  admission controller; worker RSS enforcement is still necessary. Only spill placed
  under the worker's monitored root participates in that root's aggregate watchdog.
- `reproject_many` preserves Z while transforming XY. This does not introduce a
  vertical-datum transformation or change planar indicator definitions.

No historical migrations, scientific formulas, API response shapes, raster engines,
routing engines, file-ownership leases or native serialization rules are replaced.
GeoParquet retains its metadata, Hilbert ordering, compression and tie-breaking.
Its blocking sort/materialization is not an end-to-end streaming-RSS guarantee.

## DuckDB 2.0: measured findings

The candidate was tested in a throwaway CPython 3.12.11 environment with
DuckDB 2.0.0 and PyArrow 26.0.0, without upgrading the application's environment.
Application tests reused the installed non-engine dependencies. Native geometry
matrix cells used isolated version-specific extension directories.

### Passed gates

- The existing geometry write/checkpoint/retire/reopen/decode/index probe passed
  for both 1.5.6 and 2.0.0 at 10,000 and 100,000 rows with shredding disabled.
- 2.0's EXPLAIN display renamed `RTREE_INDEX_SCAN` to `Rtree Index Scan`. The probe
  now accepts either spelling and records the full plan; it still requires the
  actual spatial-index operator. An initial false failure was not an engine defect.
- An old-format file created by 1.5.6, written and checkpointed by 2.0.0, reopened
  successfully in 1.5.6 with its spatial values intact.
- A new 2.0.0 file created with explicit `storage_compatibility_version=v1.5.6`
  reopened successfully in 1.5.6. This small probe is not a full rollback proof.

### Failed adoption gates

The wider candidate run produced 382 passes, 24 failures and 2 expected skips.
One failure was an isolated-environment subprocess missing `cachelib`, not a product
regression. Confirmed application incompatibilities include:

1. Network-tile SQL uses single-arrow lambdas, rejected by 2.0's default parser.
2. GDAL/FlatGeobuf export requires an explicit `geometry_always_xy` policy in 2.0.
3. COPY parameter binding changes break existing destination-first argument lists:
   GeoParquet can be written to the wrong filename, and projected exports can bind
   an array where a source CRS is expected. Snapshot publication consequently fails.

Do not enable legacy parser behavior globally, relax export tests, or change the
dependency pin to hide these failures. A follow-up upgrade must use explicit,
unambiguous SQL parameter binding and preserve all scientific/export contracts.

Python 2.0 migration also requires checking Arrow extraction, open-result ownership,
thread use and transaction-abort semantics even where the current tests pass.

### DuckDB 2.0.0 port

Date: 2026-11-04. The three confirmed incompatibilities above are fixed:

1. Network-tile SQL uses `lambda p: ...`.
2. `_load_spatial`, the step every spatial connection passes, sets
   `geometry_always_xy` GLOBAL; a plain `SET` does not reach the per-thread cursors.
   A FlatGeobuf with an SRS is byte-identical to the one 1.5.6 writes.
3. A COPY destination is a quoted literal. 1.5.6 binds that `?` first and 2.0 in
   textual order, and the wrong list writes a file under a value's name with no
   error, so no COPY in the DuckDB adapter depends on the position any more.

Compaction used to open its fresh file with a bare `duckdb.connect`, which skipped
`geometry_minimum_shredding_size = -1` and shredded on 2.0. It now goes through
`open_connection`. QuackOSM moved to 0.20 and the extract lookup to `osmfinder`'s
public `find_extracts_by_geometry`, so nothing here imports a private name of it.

Measured against 1.5.6 with QuackOSM 0.18.2, in two virtualenvs:

- The Las Palmas reference project end to end, three runs each under the default
  methodology: every one of 685,671 values, 41,924 geometries and 10,832
  observations matches, except 9 to 11 regional `pop_*` rollups by at most 5.8e-15,
  and each of those rows also moves between two runs of the same stack (parallel
  `sum`). Network digests are equal.
- QuackOSM on both bundled PBFs: same rows, tags and WKB. One relation's inner
  rings reorder, and they reorder between two runs of the old stack as well.
- Files: a file 1.5.6 wrote keeps its storage version when 2.0 writes and
  checkpoints it, and 1.5.6 reopens it with the same contents, a WAL from 2.0
  included. A file 2.0 creates at its default is storage version 69 and 1.5.6
  refuses it, and `switch.sh --rollback` restores no database, so `open_connection`
  pins new files to `v0.10.2`, the version 1.5.6 wrote (decision 4 of the list
  below). The Las Palmas project computed on 2.0 this way opens on 1.5.6. Raising
  the version is a separate decision, for a release after which nobody rolls back
  to 1.5.

Still open from that list: repeated workload trials (gate 3), worker restart and
cancellation on 2.0 beyond the test tiers, and the restricted-role PostgreSQL tests.

### Performance scope

`tests/perf/test_storage_map_reads.py` provides reproducible warm viewport reads
through real repository ports on the existing synthetic city fixture. The medium
fixture has 4,900 cells and 29,400 sample points. Seeding is outside the timed region;
each read returns one cell with its population observation. Baseline and empty
scenario paths are separate cases. Run repeated fresh-process paired trials on an
otherwise idle host; do not interpret one ten-round invocation as certification.

Three paired fresh-process trials on the same local machine, each with ten timed
warm reads, produced these per-process medians (milliseconds):

| Read | 1.5.6 trials | 2.0.0 trials | Median of trial medians, 1.5.6 / 2.0.0 |
| --- | --- | --- | --- |
| Baseline viewport + population | 1.626, 1.532, 1.401 | 2.648, 2.093, 2.121 | 1.532 / 2.121 |
| Empty scenario + population | 53.435, 53.259, 53.787 | 54.305, 54.631, 54.429 | 53.435 / 54.429 |

This narrow workload shows no upgrade benefit; it does not measure cold scans,
object storage, peak RSS or whole-city workflow throughput. Scenario reads still
materialize effective features before spatial filtering. That existing design is
visible here, not concealed by the now-bounded observation enrichment.

Asynchronous I/O in 2.0 is relevant to DuckDB-native and Parquet scans, especially
remote storage. It does not accelerate Rasterio, GeoPandas or routing kernels merely
because the dependency changed. The upgrade currently fails correctness gates, so
neither microbenchmarks nor upstream benchmarks justify production adoption.

## Reproduction and future adoption gates

```sh
# Use separate interpreters and caches; never install the candidate over .venv.
.venv/bin/python -m ghsci.tools.duckdb_geometry_probe \
  --versions 1.5.6 2.0.0 --require 2.0.0 \
  --python 1.5.6=/path/to/baseline/bin/python \
  --python 2.0.0=/path/to/candidate/bin/python \
  --venv-root /path/to/qualification \
  --rows 10000 100000 --shredding -1

GHSCI_BENCH_BACKEND=duckdb GHSCI_BENCH_SCALE=medium \
  .venv/bin/pytest tests/perf/test_storage_map_reads.py \
  --benchmark-json=/path/to/map-reads.json
```

Before a separate engine-upgrade PR can deploy:

1. Resolve confirmed SQL/export incompatibilities and exercise native-wrapper result
   ownership, failed transactions, cancellation and worker restart/recovery.
2. Pass mandatory tiers on both adapters, snapshot interoperability and scientific
   parity. Run restricted-runtime-role PostgreSQL tests where credentials permit.
3. Run repeated fresh-process workload trials: phase time, viewport latency, peak
   RSS and scratch use, with cold/warm conditions distinguished. Include a real city
   workflow before claiming city-scale improvements. Preserve existing tolerances.
4. Explicitly choose and test new-file compatibility, matched extensions, coordinated
   API/worker rollout, backup/restore and rollback. Do not assume pip downgrade can
   read default 2.0-format files.
5. Keep geometry shredding, Quack, VARIANT/schema changes and asynchronous-I/O tuning
   separate experiments. They are not prerequisites for this hardening release.

Primary upstream references: [migration guide](https://duckdb.org/docs/2.0/operations_manual/migration),
[Python migration](https://duckdb.org/docs/2.0/clients/python/migration),
[I/O](https://duckdb.org/docs/2.0/data/io),
[release calendar](https://duckdb.org/release_calendar).

## Hardening validation

- Fast tier run (decorator, unit and both-backend contract suites), excluding
  network/slow/pipeline/scaling markers: 6,376 passed, 14 expected/platform skips,
  and 110 subtests passed. Existing deprecation warnings remain.
- Strict type checking: all 480 source files passed.
- Repository-wide Ruff and format checks passed; all eight import contracts kept.
- Focused integration/regression run: 80 passed. Real-PostgreSQL checks cover pool ownership, principal cleanup,
  single-connection-pool reentrancy, actual readback EXPLAIN plans, dynamic tiles,
  restricted-role statistics permissions, layer export and snapshot parity.
- Session tests cover bounded settings, guarded bootstrap, failed loading,
  cleanup after cancellation and cached/missing/incompatible extension behavior.

The separate application-role DSN is not configured locally, so this is not a
claim that the dual-DSN production deployment or a city-scale load was certified.
No project databases were reset or migrated, and no production deployment occurred.
