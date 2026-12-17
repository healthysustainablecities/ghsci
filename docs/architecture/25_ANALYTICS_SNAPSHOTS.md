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
region.parquet             id, name, geometry                (GEOMETRY, OGC:CRS84)
grid_cell.parquet          id, name, population_total, geometry
sample_point.parquet       id, name, geometry
observations.parquet       feature_id, attribute_key, value_*, unit, quality_flag
indicator_results.parquet  feature_id, indicator_slug, network_mode, result_set_id, value_numeric
sample_point_results.parquet  feature_id, grid_id, one double column per sample-grain slug
manifest.json              schema version, generation, per-file sha256/size/identity, network pointers
```

The layout answers to four facts about the data, not to convenience.

**Geometry and values are separate files** because they have different
lifetimes. A generation's geometry is fixed once data preparation published it,
but the same generation can be recomputed with new indicator results, so an
indicator-only rerun rewrites only values.

**Each file records what it was written from**, as `identity` in its manifest
entry: a layer file, its rows' input generations (`digest_current_features`,
and the observation it carries) and its credits; `indicator_results.parquet`,
the ids of the current baseline result sets (a set's values never change once it
succeeded, and the file names them), unless a layer had to be left out; `scope.parquet`, the region, grid and
containment edges. A pass does not write a file whose identity is unchanged:
this generation's copy is kept, and another generation's is hard-linked in. So
a data preparation that left a layer alone exports nothing for it, and the
report phase's pass after the indicator run's own one writes nothing new.
`observations.parquet` carries no identity (the store has none across every
attribute) and is rewritten by each results pass.

**`observations.parquet` holds the grid layers too.** A grid layer is a raster
file in the store (ADR 0028); here its values are rows like any other. First
come the store's rows, ordered by attribute key and feature id, then each layer,
ordered by feature id, in a row group of its own. A square with no record has no
row. A layer that is not available (its file is missing or damaged, or it is not of
the current grid) is left out: the pass logs a warning, and the file's manifest
entry lists its key in `missing_layers`, a field only such a file has. The next
pass writes the layer once it is back. Any other error fails the pass.

**`indicator_results.parquet` holds the results on the grid the same way:** the
rows first, then each result's layer in a row group of its own. `missing_layers`
names one that cannot be read as `slug (travel mode)`. The report phase fails if
the report needs it.

**`sample_point_results.parquet` holds the per-point values, wide.** Sample-grain
results are never stored as rows (`indicators/_ephemeral.py`): the indicator run
hands over the values it holds, and this file is the only place they outlive the
run. One `double` column per sample-grain slug, beside `feature_id`; the file's
key-value metadata maps each column to its result set. `grid_id` is each point's
grid cell, its stored `spatial_containment` edge (the one `grid_sample_point_count`
counts it by), so the legacy sample-point download joins the grid download. Its
identity is the result-set ids and the digest of those edges. Geometry is not repeated: join `sample_point.parquet` by `feature_id`. A
column the run reused rather than computed is copied from the file holding that
result set (this generation's first), so the file never forces a recompute; if no
file holds it, the file is not written and its manifest entry carries
`missing_reason` instead. Written by the indicator run's results pass only (a
scenario or cancelled run writes none), so a later pass without it leaves the
entry as it is. Wide, unlike the two tables below, because it is one run's and
its columns are the run's sample-grain slugs.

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

Every layer file goes through one writer, `write_geoparquet` in
`ghsci.storage.duckdb.geoparquet`: a single DuckDB `COPY`, whichever engine
holds the rows. The DuckDB edition hands it a query on its project connection.
The Postgres edition streams EPSG:4326 WKB out of a server-side cursor, in
bounded batches, into an in-memory DuckDB, which holds the layer while it
orders it. The format itself is named in `ghsci.spatial.geoparquet`:

- **GeoParquet 2.0's native type beside a 1.x `geo` key.** `geometry` carries
  Parquet's own GEOMETRY logical type, with its CRS on the column. DuckDB writes
  it with `GEOPARQUET_VERSION 'BOTH'`, which also writes one `geo` key at format
  version 1.0.0. `'V2'` would write the same column under a 2.0.0 key, and
  DuckDB 1.3.2 refuses such a file outright ("Geoparquet version 2.0.0 is not
  supported"), while it reads the `'BOTH'` file. DuckDB 1.4.4 and later read
  both. Moving to `'V2'` is one constant once those readers stop mattering.
- **One `geo` key, DuckDB's own.** It is built from the statistics DuckDB
  gathers while writing: geometry types and bounding box included. The key used
  to be written by hand through `KV_METADATA` as well, so every DuckDB file
  carried two that disagreed (1.1.0 with no types against DuckDB's 1.0.0), and
  Parquet says nothing about which of two equal keys wins. An empty layer
  gets no key (there is nothing to describe), only the native type, which is
  what DuckDB and GDAL read.
- **OGC:CRS84.** Every export is longitude/latitude in that order, which is what
  OGC:CRS84 means and what a `geo` key without a `crs` stands for.
- **zstd at level 3, 100,000-row groups**, for the long tables and
  `scope.parquet` too. DuckDB fills a row group in whole 2,048-row vectors, so a
  full group holds 100,352 rows. Level 3 is zstd's own default. Level 15 was
  measured (below) and bought 2% for seven times the export, spent in the
  DuckDB edition under the process-wide DuckDB lock that tile and API reads
  wait on.
- **Hilbert order.** Rows are ordered by `ST_Hilbert` over the layer's own
  extent, then by id. Each row group then covers a compact patch of the city,
  so its bounding-box statistics let a reader skip it; the id breaks ties, so a
  re-export of unchanged data is still byte-identical and the two engines can
  be compared row for row. Every reader in the codebase joins or keys by id:
  the report builder looks cells up by id and takes the region `ORDER BY id`.

Beside the `geo` key, the writer adds `attribution` (`KV_METADATA`): the
generation's data credits (`ghsci.catalog.attribution`, the registry the report,
the downloads and the map read) as a JSON list, so a layer file passed on
credits OpenStreetMap with the ODbL notice and the population dataset with its
DOI. The run's publisher and the report phase read them from the project
database alone, which names no timetable (no layer file holds timetable data),
and pass them in as `layer_metadata`: the snapshot writer is part of every
indicator's code identity, and the registry stays out of it. Keys beside `geo`
are lowercase names (`spatial.geoparquet.layer_file_metadata`), and `geo` stays
DuckDB's.

The long tables carry no geometry and keep their natural keys' order:
observations by `(attribute_key, feature_id)`, results by
`(indicator_slug, network_mode, feature_id)`. On Postgres they stream through a
server-side cursor into `ParquetWriter` a row group at a time, so peak memory is
the batch rather than the table.

The network artifact is not written by this writer. It is the loader's,
GeoArrow-encoded, and its row order is part of what it means: sample points are
numbered in it. A snapshot references it rather than copying it.

### Parity

Cross-engine parity is **value-level**: identical row sequence, column names
and types, exact float equality, and geometry equal as WKB bytes for
4326-stored layers. It is *not* byte-level: the writer is shared, but one
edition feeds it a query and the other an Arrow stream, and nothing promises
the two land in identical pages. Same-engine byte stability is asserted
separately, in the contract suite.

`tests/integration/test_snapshot_parity.py` pins feature ids explicitly,
because each backend otherwise mints its own uuid7 and the check would have to
ignore the join key.

## When it runs

The materializer runs from the indicator-computation phase, on the same hooks
and generation as the PMTiles build, in two passes:

- the **geometry** pass overlaps indicator compute on a background thread;
- the **values** pass runs *after* the indicator join, where results are
  committed and current.

Overlapping the values pass would publish the previous run's numbers.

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
typed as `GEOMETRY('OGC:CRS84')` off the column's native type — no cast, no
hint. Rows within a layer file are in Hilbert order, so a reader that needs an
order asks for one.

A missing or unreadable manifest raises `SnapshotNotFoundError` rather than
returning no rows. That is the whole point of publishing the manifest last: an
incomplete build must not be able to masquerade as an empty city.

## Measured

PostgreSQL 17.10 / PostGIS 3.5.6 and DuckDB 1.5.5, synthetic grid, one generation:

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

Those runs predate the one GeoParquet writer. Its cost was measured on a
noisier four-core machine (DuckDB 1.5.5, PostgreSQL 16 / PostGIS 3.4), 200k
cells, against the code before it on the same machine:

| Writer | DuckDB export | DuckDB snapshot | Postgres snapshot |
|---|---|---|---|
| Before (`ORDER BY id`, `KV_METADATA`) | 1.1–2.3 s | 8.07 MB | 7.91 MB |
| Hilbert order, zstd level 3 | 2.1–2.4 s | 8.46 MB | 8.60 MB |
| Hilbert order, zstd level 15 | 15.5–18.3 s | 8.26 MB | 8.40 MB |

Hilbert order costs size on this synthetic grid (the grid file grows from
4.90 to 5.29 MB), because id order on a regular grid already lays neighbours
side by side; what it buys is row groups that a spatial filter can skip.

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

- **No GeoParquet `covering` bbox column.** The native GEOMETRY type already
  records each row group's bounding box in its statistics, which is what a
  covering column would add for a reader that skips row groups.
- **No DuckLake.** Its writer is DuckDB-only — the Postgres edition exports its
  own data, and routing through `postgres_scanner` would pull every row over
  the wire. It is also a network-fetched extension on an exactly-pinned engine,
  and its catalog and time-travel machinery duplicate a fifty-line manifest.
  Revisit if snapshots ever need multi-writer or time travel.
- **No scenario snapshots.** Snapshots are baseline-only; scenario workflows
  are disabled in this release, and scenario overlays are computed live.
- **No `pg_duckdb` / FDW.** PostGIS↔duckdb-spatial geometry mapping is still
  rough, and the snapshot lane gets the same benefit with no coupling.
