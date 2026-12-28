# 28. Every value on the grid is stored once, as a raster file

- **Status:** Accepted, 2026-12-15. All five slices are built and passed the gate on real Rome and Las Palmas, 2026-12-16, but for the points under "Not proven yet". The owner chose one raster file per layer after the comparison below.
- **Deciders:** Rossano (owner)
- **Amends:**
  - [ADR 0027](0027-rasters-are-served-as-value-tiles.md), decisions 2 to 5: the map reads the stored layers, so the map's own copies of the grid values go. The tiles, their encoding, the block rule and the browser side stay.
  - [ADR 0022](0022-raster-layers-are-loaders.md): its pattern, a file plus a small database record, now covers the grid's values too. The satellite layers do not change.
  - [06_CANONICAL_DATA_MODEL.md](../architecture/06_CANONICAL_DATA_MODEL.md) and [05_DATA_PIPELINE.md](../architecture/05_DATA_PIPELINE.md): "Observations are long-format", "Raster zonal stats produce observations" and "Published computed metrics go to `curated.indicator_result`" stop being true of `grid_cell`.
- **Depends on:** `95f2231d7` (bulk writes with COPY, branch `fix/postgres-copy-writes`). Grid features, sample points and their results are still rows.

## Why

ADR 0027 made the map read grid layers as rasters. It left the values themselves as one database row per square per value, and did not say so.

On the complete Rome project (171,976 squares, Postgres):

| | Rows | Size |
|---|---|---|
| Inputs on the grid: 19 keys (population, greenness, heat) | 3.27 M | 1.1 GB, plus 0.6 GB of provenance |
| Results on the grid: 53 indicators | 5.65 M | 2.9 GB |

- **Time:** the urban heat step takes 397 s of the 503 s of data preparation. It writes 2.75 M of those rows.
- **Failure:** those rows are what exceeded PostgreSQL's 1 GB limit for one statement. COPY makes the write possible; it does not make it small.
- **Copies:** a heat value is stored up to three times: as an input, as the result that repeats it, and in the map's file. Population is stored twice as an input alone: as an observation and, on two of the grid types, in each square's attributes.

Almost every reader wants only "the value of each square". The grid is a regular lattice, so that is a raster.

## Goals

1. One rule for every value on the grid: stored once, as a raster file, read by the indicators, the API, the exports and the map.
2. The same numbers as today.
3. The same code in both editions.

**Not goals:**
- **Less code.** About 700 lines that serve only grid rows go; the file store adds its own.
- **Shapes.** Streets, places, parks, sample points, regions and custom areas stay in the database, with their values.
- **The grid's squares.** They stay features: containment, sample points, exports and custom areas refer to them.
- **Kernels over arrays.** Kernels keep receiving `{feature id: value}`.

**It has failed if** a project can show a value that does not belong to its current grid or settings, or if rows and files can both hold a grid value.

## Decision

1. **One layer is one file.** A layer is one value per square: an input key (`lst_c`, `population_total`) or one result set of an indicator whose `result_grain` is `grid_cell`.
   - **Format:** a tiled GeoTIFF in the grid's own CRS: 256 px blocks, DEFLATE, `PREDICTOR=3`, the bands one after the other (`INTERLEAVE=BAND`) so that the map reads the values alone, no overviews. It spans every current square of the grid, the buffer ring included. Rows and columns can be negative, so the raster starts at the smallest of each, as the map's files do now.
   - **Two float64 bands:**
     - **value**, exactly as computed, NaN where there is none;
     - **state**, the `quality_flag`: 0 no record for this square, 1 `ok`, 2 `null`, 3 `low_coverage`, 4 `imputed`, 5 `interpolated`, 6 `suspect`. An input holds only `ok` and `null`. A result keeps the flag its kernel gives, and `suspect` for a value outside the declared range of its indicator.
   - Both bands are float64 because a GeoTIFF has one data type. The sizes measured below include the state band.
   - **Numbers only.** No input or result on the grid holds text or JSON today. Writing one is an error.

2. **A file is named by its content and never changes.**
   - Its path is `{artifact root}/grid/{digest}.tif`. The digest covers the two arrays, the grid's digest and the format version. It is not a digest of the file's bytes, which depend on the GDAL version.
   - Writing the same values again writes nothing. Two processes writing the same digest at once are safe: each stages its own file and the rename is atomic.
   - It is staged, synced and renamed with `spatial/_publish.durable_replace`, as the map's files are now.

3. **The database says which file is current, in the records that already exist where there is one.**
   - **Results:** `indicator_result_set` gains `grid_layer_digest` and `grid_digest`. Publication, pruning of superseded results, "Clear results", row-level security and the move between editions then follow the result set, with no new life cycle.
   - **Inputs:** one small table in each edition, `curated.grid_input`, with one row per key: `attribute_key`, `digest`, `grid_digest`, `unit`, `lineage_json`, `source_id`, `ingestion_run_id`, `updated_at`. On Postgres it has `project_id` and the row-level security of `observation`.
   - **Inputs keep no history.** A new layer replaces the row. Nothing in the app reads retired grid values; only the move between editions copies them. The same digest and facts leave the row untouched.
   - **The lattice** moves to the database too (`curated.grid`: one row, the CRS, the geotransform and the grid digest), written by the grid loader in the transaction that writes the squares. Today it is in the loader's manifest, which is written after that transaction and may fail to be.

4. **The file is written first, then the record, in the step's own transaction:** the loader step's, or the one that marks the result set `succeeded`. A process killed in between leaves a file that nothing names, which a later prune removes. A record can never name a file that was not completely written.
   - GDAL raises nothing when the disk fills, so the staged file is read back and compared before the rename. A difference is an error, and nothing is published.

5. **A square is found by its row and column; values travel with feature ids.**
   - `GridIndex` holds the squares of the current grid: feature ids, rows, columns, the lattice and the raster's extent. Reading it from the grid's features takes 0.2 s for Rome. An open project keeps it while its grid stands: on DuckDB as long as the server runs, on Postgres for one run or one request, so a request that reads a layer pays for it once.
   - Row and column are present on every square and unique in both test cities. `cell_key` cannot serve: Rome's grid has none.
   - **A writer gives ids with its values,** and the store places them. Arrays in "the grid's order" are not accepted: a fresh grid and a reused one list their squares in different orders, so values could land on the wrong squares with no error.
   - **The grid digest** covers the lattice and every square's feature id, row and column. Loading the same grid again keeps it.

6. **When the grid changes, every layer of the old grid stops being readable.** The input rows go in the grid loader's transaction, and a result set whose `grid_digest` is not the current one has no values. Readers treat it as decision 12 says, and the project shows its indicators as needing a run.
   - **A run in which an indicator fails** publishes what it computed, and the failed indicator is "not computed". When every indicator fails, nothing is published and the previous results stay.
   - **Amended 2026-12-22 (owner's decision).** Until then such a run published only when no result of the current grid was served; otherwise the previous results stayed, so that a complete set was never replaced by a part of it. The phase still counted as done, so those older results were marked current for the new settings, and one indicator that always fails kept every new result of its project from being shown.
   - **Added 2026-12-28.** What a run published cannot change. So when a run is taken up again after a restart, an indicator that had failed stays failed and is not tried again; the next run computes it.

7. **A step is up to date only if its layers are.** A loader is skipped when the digests in its manifest match what is stored. For the grid those digests are the layers':
   - the manifest records the digest of every grid key the step wrote, and the absence of every key it retired;
   - another digest, a missing row or a missing file means the step runs again. Without this, changing the heat method and changing it back would skip the step and keep the wrong layers, because only its two season dates would still be compared;
   - the reuse keys of consumers and indicators use the same digests, so an input rebuilt with equal values leaves what is downstream untouched, as now;
   - a layer's unit and provenance note are not in this proof. A change of either alone does not run the step again.

8. **One module reads and writes layers:** `ghsci/storage/grid_layers.py`, reached as `ProjectBackend.grid_layers`. The editions differ only in the SQL of the records. The backend is given the project's artifact folder, which Postgres's does not have today.
   - It gives what the row repositories give for the grid now: current values by feature id, with or without nulls; the values of a result set; the digest; whether a key exists; retirement of a key.
   - **Callers choose by grain:** `grid_layers` for `grid_cell`, the repositories for everything else. A key such as greenness's lives on squares, parks and the region at once, so retirement names the grain as well as the key.
   - **The row path refuses the grid.** Writing a `grid_cell` observation or result row raises. There is one way to store a grid value.

9. **Loaders hand over layers.** A loader's batch carries, per grid key, a unit, one provenance note, the feature ids, the values and the states. Urban heat and greenness already compute arrays, and stop building an `ObservationWrite` per square.
   - **Population is no longer copied into the squares' attributes.** The code names the loader's own filter as that copy's only use.
   - **Provenance is one note per layer.** The notes that differ per square are dropped (owner's decision 1).

10. **The population-weighted city average moves from SQL to Python.** `aggregate_weighted_by_parent` goes from both editions (about 300 lines). One function computes it from the value layer, the population layer, the overlap fraction and the containment edges, under the same policies: whole or shared border squares, and missing values left out or counted in the weight. State 2 counts as missing; state 0 is not there at all. Scenarios already use a Python version; the two become one.
    - Both sums are exactly rounded (`math.fsum`), so a result does not depend on the order of the squares or on a query plan.
    - `aggregate_by_parent` stays for values that are rows. For the grid the same function runs without weights.

11. **The map reads the same files.**
    - **What goes:** the float32 copies and the three-band weighted files.
    - **What replaces them:** publication writes a small immutable record per map layer, `{artifact root}/rasters/{key}.json`: the value layer's digest, the block rule, the population layer's digest for a weighted rule, the key of the reporting-scope mask, and the grid's digest, without which a file cannot be checked. The key is the digest of that record.
    - **The scope mask** is one `uint8` GeoTIFF per grid and scope, in the same folder, 1 inside. It is keyed by `scope_digest`, as now, so building a URL does not read every containment edge.
    - The tile route reads the record and the files it names, and needs no database, so the map still draws during a run. Off-scope squares and states 0 and 2 read as no data. A value with any other flag is drawn, as now.
    - The two layers are checked against their digests once, when the raster's facts are first read. A tile reads a few blocks and is not checked: a file damaged later, and that still opens, draws wrong until the server restarts.
    - Composites keep their hard links, and URLs and TileJSON keep their shape.

12. **A missing or outdated layer is "not computed", in every reader.**
    - Reading one raises `GridLayerUnavailable`. The resolver stops the indicator, the API answers as it does for an indicator that has not run, the map says the layer is not available, and an export leaves the layer out and says so. None returns an empty or partial result.
    - A damaged file is the same to a reader: each read checks the values against the digest. Only opening the file shows it, so the phase stays current. Maintenance's integrity check names it, its repair removes the file, and the ordinary run rebuilds it. A run that would reuse a damaged result opens it, sees the damage and makes it again.
    - A missing file makes its phase out of date, so the ordinary run rebuilds it: data preparation records the files it published with, and is current only while they exist. The check reads no project database, which a run may hold locked.
    - A run that was stopped part-way keeps the published output current only if it used the same app version and the same pinned sources. Another version may have moved the grid and dropped its layers.
    - A heat or greenness step that fails, such as when Earth Engine is down, still publishes without its layer, as on a first run.
    - The worker marks the result set whose file is missing as `failed` before it computes again, as it does for a stale `running` one. Otherwise the same fingerprint raises `DuplicateRunError`.

13. **Pruning.** A file goes when no input row, no result set and no map record names it.
    - It runs inside a run, after superseded results are pruned, and in maintenance when the project is admitted as idle; "Clear results" does it too. It never runs beside a writer: Postgres has no project lease, and a writer may be about to reuse an old file.
    - A reader that found the record and then not the file looks the record up once more before it raises.
    - A failed lookup removes nothing, and neither does a project with no grid record: its files stay until it has a grid again, or is reset or deleted. Reset and delete already remove the artifact folder.

14. **Exports keep their columns and values.** `observations.parquet`, `indicator_results.parquet`, the grid's GeoParquet, CSV and GeoJSON are filled for the grid from the layers. So are the choropleth statistics. Maintenance's integrity audit checks layers: the file is there, and its grid is the current one. The move from DuckDB to Postgres checks every file a copied row names, copies it when the server has another data folder, and writes the map's records there. A missing or damaged file stops the move of that project by name, and nothing of it stays.

15. **Access.** Files have no row-level security. Every route that reads one passes `require_project` and looks the digest up in that project's own folder, as tiles do today. A digest is validated and never used as a path.

16. **Backups must include the folder.** The documented server backup covers Postgres and the two SQLite files, not the artifacts. Files never change, so a one-way copy to the same store is enough: `rclone copy` of new files every 30 minutes, encrypted with a passphrase of its own: the copy runs as the app's user, who must not be able to read the Postgres backups. It takes `grid/`, and the map's records and scope masks from `rasters/`: without them a restored map has no grid layer, and no project asks for the run that writes them. The composites are not copied; the loaders make them. The copy deletes nothing, so the store keeps for good the files a project dropped, and those of a deleted project: a database restored to a past moment finds its files, and the store only grows. A rule that expires objects by age cannot replace that: it counts from the upload, not from the removal. The restore drill fetches the files the restored database names, and fails when the store lacks one. A restore that lacks one falls under decision 12. Like the rest of that section, it stays off until the owner provisions the store.

17. **Scenarios.** Overrides apply to the values after they are read, with the overlay used now, and a scenario result on the grid is a layer like any other. A square added by a scenario is refused: the API offers no scenarios and no project holds one. The comparison view is computed in Python for the grid.

18. **Existing projects are run again.** The migration removes the results and the values on the grid. Downloads are kept, so the run that follows does not fetch them again. The owner has accepted that projects are recomputed.

## Decided by the owner

1. **The notes that differ from square to square are dropped.** They are: how many source pixels were valid, empty or outside (population, on metric and canonical grids); how many sample points a percentage comes from, which `grid_sample_point_count` already gives; and, in Las Palmas, whether an access value is 0 because nothing was within reach. Nothing in the app reads them and no export contains them.
2. **After the grid changes, and until the indicators run again, the map says "not available"** and the project is marked as needing a run. The old results are not shown.

## What was measured

53 layers of the real Rome project, 171,976 squares each, on a busy Mac, 2026-12-15. Storage only, without the app around it.

| Option | Write a layer | Read a layer | Size | Correct while written | Map reads it as it is |
|---|---|---|---|---|---|
| **GeoTIFF file** | 51 ms | 16 ms | 0.30 MB | yes | yes |
| Strict COG | 86 ms | 21 ms | 0.64 MB | yes | yes |
| GeoTIFF inside Postgres | 47 ms | 15 ms | 0.31 MB | yes | yes |
| Zarr (GDAL) | 19 ms | 2 ms | 0.21 MB | no, as tested | not tested |
| Parquet file | 8 ms | 1 ms | 1.03 MB | yes | no |
| DuckDB file | 8 ms | 1 ms | 0.53 MB | no, locked | no |
| DuckLake | 12 ms | 7 ms | 0.92 MB | yes | no |
| Postgres, a column per layer | 1,164 ms | 330 ms | 34 MB | yes | no |
| Postgres, a row per value (16 layers) | 731 ms | 487 ms | 48 MB | yes | no |

- **Exact:** every option returned every value bit for bit.
- **City averages:** 21 of 21 match the app's own SQL on the same rows, to 3e-14. In the check against the code, a plain Python sum matched all 31 stored averages of the complete Rome and all 34 of Las Palmas to 6e-15.
- **Tiles:** 213 of 223 are byte-identical to the present map file's. The other 10, at zooms 9 and 10, differ by at most 7 of 16.7 million steps. Median 7 to 10 ms, against 4 to 8.
- **Killed writers:** 12 of 12 times the file was intact.

### Slice 1 inside the app

2026-12-16, the same Mac, each against a run of the row-based code of the day before.

| | Rome, Postgres | Las Palmas, Postgres | Las Palmas, DuckDB |
|---|---|---|---|
| Heat and greenness values compared, flags included | 3,095,568 | 286,542 | 286,542 |
| that differ | 0 | 0 | 0 |
| Results compared | 5,651,314 | 543,951 | 543,951 |
| that differ | 0 | 0 | 0 |
| Size of the 18 files | 2.2 MB | 0.6 MB | 0.6 MB |

- **Time, Rome:** the heat step took 125 s, against 397 s. Writing its 16 layers takes 3 s (limit 10).
- **Memory, Rome:** data preparation with only the heat step to compute peaks at 1.8 GB (limit 2).
- **Deleted files:** a file removed by hand came back byte for byte after an ordinary run, on Las Palmas in both editions.
- **The upgrade** took about 1 min 45 s on a 6 GB database, and the server does not answer meanwhile. Every prepared project then asks for one run.

### All slices inside the app

2026-12-16, the same Mac, data preparation and indicators computed again, against the same row-based run.

| | Rome, Postgres | Las Palmas, Postgres | Las Palmas, DuckDB |
|---|---|---|---|
| Input layers compared (with population) | 19 | 19 | 19 |
| Results on the grid compared | 5,651,244 | 543,878 | 543,878 |
| values that differ, in either | 0 | 0 | 0 |
| Region and area results compared | 70 | 73 | 73 |
| largest relative difference | 5.1e-15 | 5.7e-15 | 5.3e-15 |
| Size of every grid file | 13.7 MB | 2.1 MB | 2.1 MB |

- **The averages that moved** (21 of 70, 33 and 31 of 73) are those weighted by people: they are now summed exactly, in one function for both editions.
- **Time, Rome:** the indicators take about 120 s, against 395 s. Data preparation takes 200 s.
- **Map:** 54 layers in Rome and 57 in Las Palmas, 9,924 tiles at zooms 9 to 14. From the zoom where each square has its own pixels, every tile is byte for byte the one of the float32 copies, and each pixel holds its square's stored value to the precision of float32. Below it only weighted layers move, by that precision. No square gained or lost a value.
- **Tile time, Rome:** on 12 weighted layers, the median render is 8.3 ms over zooms 9 to 14, at most 9.3 ms at any one zoom, and 20.6 ms for the slowest tile.
- **The move:** Las Palmas went from DuckDB to an empty Postgres with another data folder. Every value and map layer is the same, the project is up to date with no run, and the original file did not change.
- **A lost or damaged result file:** the app notices both a missing file and, in Maintenance, a damaged one. An ordinary run makes the layer again.

## Not proven yet

- **The backup** against a real store. The copy, the restore and the refusal without a passphrase were tried with rclone on a local folder.
- **A change of heat method, or of the grid, and back on a real city.** Tests cover the method both ways, and that a changed grid drops its layers; the other method needs other imagery.
- **Canonical Mollweide grids.** Neither test city has one; rows and columns come from the same code.
- **Tile time on data that does not compress.** On a synthetic weighted layer of 171,988 random values and a busy Mac, the median is 15 to 18 ms over zooms 9 to 14, and 27 to 28 ms at zooms 8 to 10; the old files took 16 to 19 ms.
- **Zarr's failures** come partly from how the test replaced its folders; a transactional Zarr store was not tested.

## Gate

On real Las Palmas (both editions) and real Rome (Postgres), each against a run of the row-based code on the same inputs:

1. **Values:** every square of every layer is equal bit for bit, nulls and flags included. The flags no data holds, and a null under "count in the weight", have unit tests.
2. **Region and area results:** equal to a relative 1e-12.
3. **Map:** every in-scope square reads its stored value within one step, at two zooms; off-scope squares read no data.
4. **Cost, Rome:** the grid layers of one run take at most 50 MB (about 72 layers), writing the heat layers at most 10 s, and the heat step's peak memory at most 2 GB.
5. **Tiles:** the median cold render is at most 15 ms. Rome's layers meet it at every zoom; a synthetic layer of random values does only from zoom 12 (see "Not proven yet").
6. **Failure:** killing the process at each point between file and row leaves a project that opens, shows the previous values and completes when run again. A deleted file is rebuilt by the next run.
7. **Nothing stale:** change the heat method and change it back; change the grid and change it back. The layers shown are always those of the current settings and grid.
8. **No row of the grid:** after a run, `observation` and `indicator_result` hold none, and no square's attributes hold its population.

If 1 or 2 fails, the design is wrong and stops there.

## Order of work

Each slice is reviewed before the next, and all ship in one PR: between slices a value may still be stored in two ways.

1. **The store, with urban heat and greenness.** The index, the lattice and the input table in both editions; the manifest digests (decision 7); the planner's presence check, the retirement of the other heat method's keys, the resolver's and the reuse keys' reads, and `observations.parquet` for those keys. Rows are refused for those keys. **Gate 1, 4, 6 and 7 on Rome before going on.**
2. **Population,** with its readers in sample points, custom areas and the map, and the end of the copy in the squares' attributes.
3. **Grid results** and the weighted average.
4. **The map** on the same files.
5. **The rest,** built together with slice 4: the other exports, the audit, the move between editions, scenarios, backup, the migration's clean-up, the removal of every grid-only row path, and the documents named above.

## Alternatives considered

- **The GeoTIFF inside the database.** The runner-up: transactions, row-level security and backups would cover it. Rejected because the desktop edition's DuckDB file is locked during a run, so the map would need a second copy there and the editions would differ.
- **A column per layer.** Layers are computed one at a time, and each then rewrites every row. The 1.4 s once measured for 16 heat values assumed they were written together.
- **Parquet, DuckDB or DuckLake.** Faster by tens of milliseconds per layer, and the map still needs a raster of its own: two stores, one derived from the other.
- **Strict COG.** Its overviews double the size, and the block rule cannot use them. Nothing reads these files over HTTP ranges.
- **Zarr.** A folder of files per layer, so replacing one is not a single rename.
- **Rows with COPY only.** It removes the crash and keeps the 8.9 million rows.

## Consequences

- Grid values leave SQL. A question across squares needs the exports or Python.
- The files become data, not a cache: losing the folder loses results until the next run, which needs Earth Engine for the satellite layers.
- The resolver, the API and the exports choose between two stores by grain. Decision 6 keeps that choice in one place per caller and makes the wrong one an error.
- A new raster layer on the grid is one array handed to one writer. It reaches the indicators, the exports and the map with no storage code.
