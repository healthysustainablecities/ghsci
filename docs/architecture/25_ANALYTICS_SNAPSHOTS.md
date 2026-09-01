# 25. Analytics snapshots

## The problem

One database was answering two questions with opposite shapes.

The request path asks small, indexed, latency-sensitive questions: one tile,
one page of features, one indicator's values for a grid. The batch path asks
the opposite: read *everything*, join it, aggregate it, and take as long as it
takes — benchmark runs, cross-engine parity checks, city comparisons, and the
report phase when it lands.

Serving both from the canonical store means the second kind of work competes
with the first for connections, buffer cache and the DB gate's execution slots.
It also means a long analysis reads a table that other runs are still writing,
so "the answer" depends on when you asked.

## The shape

Four lanes, each engine doing what it is actually good at:

| Lane | Engine | What it owns |
|---|---|---|
| System of record | PostgreSQL/PostGIS (server) or DuckDB (local) | Transactions, foreign keys, current-row versioning, orchestration state, row-level security |
| Compute | DuckDB, in-process | Loaders and indicator inputs — already true before this document, via the OSM parquet path and the network artifact |
| **Heavy reads** | **DuckDB over published GeoParquet snapshots** | **Batch analysis, at a fixed generation, touching no database** |
| Serving | PMTiles archives + dynamic MVT | Map tiles |

Two invariants hold the design together:

- **DuckDB never writes canon.** Every write reaches the store through
  `apply_curated_write_batch`. A snapshot is derived, disposable, and
  reproducible from the store; the store is never reproducible from a snapshot.
- **No live API read is served from a snapshot.** Snapshots lag by construction
  (they are per-generation), so serving from them would show stale data. The
  request path keeps reading the store.

## What a snapshot is

A directory of parquet files and one manifest, under
`artifacts/<project_id>/snapshots/<data_generation>/`:

```
region.parquet             id, name, geometry                (EPSG:4326 WKB)
grid_cell.parquet          id, name, population_total, geometry
sample_point.parquet       id, name, geometry
observations.parquet       feature_id, attribute_key, value_*, unit, quality_flag
indicator_results.parquet  feature_id, indicator_slug, network_mode, result_set_id, value_numeric
manifest.json              schema version, generation, per-file sha256/size, network pointers
```

The layout answers to four facts about the data, not to convenience.

**Geometry and values are separate files** because they have different
lifetimes. A generation's geometry is fixed once data preparation published it,
but the same generation can be recomputed with new indicator results — the same
reason baked PMTiles archives must always rebuild. Splitting them makes the
geometry files genuinely safe to skip when present, so an indicator-only rerun
rewrites only values.

**The long tables are long, not pivoted**, because attribute keys and indicator
slugs are open-ended. A wide file would need columns discovered at write time
and would change shape between generations of the same project. Consumers pivot
at read time (a one-line DuckDB `PIVOT` over the long table).

**`network` is referenced, not copied.** Its geometry already lives in an
immutable, content-addressed GeoParquet artifact written by the loader. The
manifest records the pointers; duplicating the project's largest file per
generation would buy nothing.

**The manifest is authoritative and written last.** Its presence is what says a
snapshot is complete. Any failure aborts the pass without writing one, so a
partial directory can never be read as a snapshot — and an empty result still
writes a file, because "no rows" and "not built" must not look alike to a
reader whose completeness check is a file's presence.

`catalog.file_asset` gets exactly one row per generation — the manifest — not
one per file. Per-file rows would dangle the moment retention pruned them, and
the reader is manifest-driven anyway.

## Writing

Both engines write GeoParquet with EPSG:4326 WKB geometry, zstd compression,
and `ORDER BY id`. The ordering is load-bearing: it makes a re-export of
unchanged data byte-identical, and it lets the two engines be compared row for
row rather than after a re-sort.

The `geo` file metadata is written by hand on both sides — through `COPY`'s
`KV_METADATA` on DuckDB, through the Arrow schema on Postgres. A parquet file
is only *Geo*Parquet because of that one key, and inheriting a library's format
defaults across a version bump is not something to do silently.

Postgres writes through pyarrow rather than pyogrio, because neither pyogrio's
bundled GDAL nor duckdb-spatial's has a Parquet driver. The long-table exports
stream through a server-side cursor into `ParquetWriter` a row group at a time,
so peak memory is the batch rather than the table.

### Parity

Cross-engine parity is **value-level**: identical row sequence, column names
and types, exact float equality, and geometry equal as WKB bytes for
4326-stored layers. It is *not* byte-level — the two parquet writers differ in
page layout, dictionary encoding and statistics, and demanding they agree would
be demanding one engine reimplement the other's writer. Same-engine byte
stability is asserted separately, in the contract suite.

`tests/integration/test_snapshot_parity.py` pins feature ids explicitly,
because each backend otherwise mints its own uuid7 and the check would have to
ignore the join key.

## When it runs

The materializer runs from the indicator-computation phase, on the same hooks
and generation as the PMTiles build, and mirrors its ordering for the same
reason:

- the **geometry** pass overlaps indicator compute on a background thread;
- the **values** pass runs *after* the indicator join, where results are
  committed and current.

Overlapping the values pass would publish the previous run's numbers — exactly
the bug the baked-tile split already exists to prevent.

Failures are optional-task: logged, run unaffected. Nothing in the request path
depends on a snapshot.

## Retention

Each pass prunes superseded generations beyond
`spatial_serving.snapshot_retention` (default 2). Ordering is by the manifest's
`created_at`, **never** by directory name — generation ids are UUIDs, and
uuid7's time ordering is a property of the id rather than a promise of the
layout. A directory with no readable manifest is a crashed build and prunes
first. `snapshot_retention = 0` disables pruning, for deployments doing
longitudinal work across generations.

## Reading

```python
from ghsci.analytics import open_generation_snapshot

snapshot = open_generation_snapshot(artifact_root)          # latest
with snapshot.session() as con:                             # one view per file
    con.execute(
        "SELECT r.indicator_slug, "
        "       sum(r.value_numeric * g.population_total) / sum(g.population_total) "
        "FROM indicator_results r "
        "JOIN grid_cell g ON g.id = r.feature_id "
        "GROUP BY 1"
    ).fetchall()
```

Views are registered over `read_parquet` rather than loading the files, so
DuckDB pushes projections and filters into the scan. Geometry columns arrive
typed as `GEOMETRY` off the file's own metadata — no cast, no hint.

A missing or unreadable manifest raises `SnapshotNotFoundError` rather than
returning no rows. That is the whole point of publishing the manifest last: an
incomplete build must not be able to masquerade as an empty city.

## Measured

`bench/bench_snapshots.py`, PostgreSQL 17.10 / PostGIS 3.5.6 and DuckDB 1.5.5,
synthetic grid, one generation:

| Cells | Engine | Export (geometry + values) | Snapshot size | Store query | Snapshot query |
|---|---|---|---|---|---|
| 50k | DuckDB | 0.06 s | 2.0 MB | 0.040 s | 0.021 s (1.9×) |
| 50k | Postgres | 0.16 s | 2.0 MB | 0.033 s | 0.023 s (1.4×) |
| 200k | DuckDB | 0.14 s | 8.1 MB | 0.178 s | 0.022 s (8.2×) |
| 200k | Postgres | 0.51 s | 7.9 MB | 0.154 s | 0.023 s (6.6×) |

The shape matters more than the ratio: snapshot query time is flat as the city
grows (~0.022 s at both sizes) while the store's grows with it, so the gap
widens with scale. Export costs about half a second and eight megabytes per
generation at metro scale.

### One trap, worth recording

An early version of the bench seeded through `bulk_insert_features` rather than
`apply_curated_write_batch`. That skipped the post-write `ANALYZE`, Postgres
planned the layer export's observation join on `reltuples = -1`, and the export
took **159 seconds** instead of 0.09. The 0.11 s `ANALYZE` is the entire
difference. Benchmarks that bypass the production write path measure the
planner's ignorance, not the feature.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `spatial_serving.snapshots_enabled` | `true` | Write snapshots during indicator runs |
| `spatial_serving.snapshot_retention` | `2` | Superseded generations to keep; `0` disables pruning |

## Deliberate non-goals

- **No GeoParquet `covering` bbox column, no Hilbert sort.** A snapshot file
  spans one city, so intra-file spatial pushdown buys almost nothing, while
  `ORDER BY id` buys determinism and merge-friendly joins.
- **No DuckLake.** Its writer is DuckDB-only — the Postgres edition exports its
  own data, and routing through `postgres_scanner` would pull every row over
  the wire. It is also a network-fetched extension on an exactly-pinned engine,
  and its catalog and time-travel machinery duplicate a fifty-line manifest.
  Revisit if snapshots ever need multi-writer or time travel.
- **No scenario snapshots.** Snapshots are baseline-only; scenario workflows
  are disabled in this release, and scenario overlays are computed live.
- **No `pg_duckdb` / FDW.** PostGIS↔duckdb-spatial geometry mapping is still
  rough, and the snapshot lane gets the same benefit with no coupling.
