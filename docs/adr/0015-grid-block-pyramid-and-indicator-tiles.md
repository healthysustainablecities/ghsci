# 15. Overview grid blocks are stored once per grid, and every indicator can paint from tiles

- **Status:** Accepted — 2026-10-13. Superseded by [ADR 0027](0027-rasters-are-served-as-value-tiles.md) (2026-12-14), except
  decision 7, which it keeps. Landed in four steps:
  - the stored pyramid and its use by the dynamic route (#671);
  - indicator values on dynamic tiles, `?indicator=` (#682);
  - one paint path in the browser, with the feature-state join removed (#688);
  - a bake that keeps every block the dynamic route serves (decision 6).
- **Deciders:** Rossano (owner)
- **Supersedes:** ADR 0012 decision 2 (the feature-state join as the fallback for an unbaked metric).
- **Related:**
  - `src/ghsci/spatial/grid_pyramid.py`
  - Postgres migration `0019_grid_pyramid.sql`, DuckDB project migration `0016_grid_pyramid.sql`
  - `src/ghsci/api/routes/layers.py`
  - `svelte/src/lib/components/results/ResultsMapImplementation.svelte`, `sourceSwap.ts`
  - measurement report `ghsci-dynamic-indicator-tiles-measurement-2026-10-13` (owner's reviews folder)

## Context

The results map paints an indicator from attributes baked into the grid's PMTiles archive (ADR 0012). The archive is baked after the last indicator of a run, holds at most 24 indicators, and a failed bake is swallowed. An indicator has no tiles to paint from in four cases:
- while a run computes;
- after a failed bake;
- past the 24-indicator cap;
- on a deployment without tippecanoe.

On a grid above 15,000 cells the map then shows "Not on the map yet".

The dynamic tile route could carry the value. A prototype showed it reproduces the baked values exactly: 0 mismatches over 263k features on Las Palmas and 552k on Rome, bit-identical at native zooms.

Overview zooms were the obstacle. Below `PYRAMID_NATIVE_Z` a grid tile is drawn as aggregate blocks, and the route built every block on every request: project each cell's centroid, look up its population and value, dissolve the members. On Rome (171,976 cells) that is 0.7–1.0 s median per tile at z8–11, and 5–14 s for each whole-city tile at z0–7. The route was already slow there without values: 1.5–10 s.

## Decision

1. **Store the overview blocks once per grid.** `grid_cell_block` holds each current cell's finest block key (z11), its population and whether it is in the reporting scope. `grid_block` holds every block at z0–11, dissolved in EPSG:3857, with its first member's real id.
   - The rules are exactly the bake's: the 3857 centroid, `floor` of the key, and the block mean (a count takes its largest member; see decision 7).
   - A contract test holds the two engines and the bake to the same rows at every zoom.
2. **Key the pyramid by its inputs, not by a run.**
   - The key is a digest of the input-generation identities of the grid cells, their population, the region features and the region's containment edges.
   - A project keeps one pyramid, replaced whole in one transaction.
3. **Build it beside the tiles, never in a request.**
   - The publisher builds it on its own overlapped thread, joined before a run reports a terminal status, and ahead of the archive switches, because a deployment without archives depends on it most.
   - A data-preparation run builds it, so the indicator phase finds it stored. The indicator phase's own call retries a failed build and backfills older projects.
   - A build failure is logged and swallowed. Overview tiles then keep building their blocks per request.
4. **Overview tiles read the stored blocks** whenever the current grid's pyramid is stored, selecting them by their own geometry against the tile envelope.
5. **Values ride dynamic tiles** (`?indicator=<result_set_id>`), named by the slug as on the baked archive. The browser therefore paints every grid indicator through one path, `["get", slug]`, and the feature-state join is removed, with its `format=arrays` and `/indicator-results/feature-ids` transport. A switch to tiles not yet on screen loads them into a second, invisible source and flips the two once every tile in view is in, so it never paints a blank frame. A result set asked for before its grid's pyramid exists answers 409; the map says "Not on the map yet" and asks again, backing off to a minute.

6. **The bake keeps blocks smaller than a pixel.** tippecanoe folds such polygons into squares standing for their summed area by default, and drops a lone one; a city is a few pixels at low zooms, so the archive lost whole blocks there (one at each of z0, z1, z6 and z7 on Las Palmas, z5–z7 on Rome) that the dynamic route serves. Pyramid stages pass `--no-tiny-polygon-reduction`, and bake plan version 3 rebuilds each baked archive once, on its project's next run.

7. **An overview block of a count shows its busiest cell.** Added 2026-11-04. A block's value stays on the per-cell scale the map's classes are cut on, and a mean does not hold that for a sparse count: on a 100 m grid Turin's cells rarely hold a bar, so a block's mean was a fraction under every class, and 179 of the 188 blocks holding a bar painted as empty at z10. A sum would leave the scale as blocks grow. `block_rule` (`storage/interfaces/feature.py`) is the one rule of the bake and of dynamic tiles, on both engines: `unit = 'count'` takes the largest member, `weighted_mean` the population-weighted mean, and the rest the plain mean.

## Consequences

- An overview tile costs a read of the blocks it shows, not a pass over the whole grid. On a synthetic 250k-cell grid around Rome (`bench/bench_grid_tiles.py`, first reads, local Postgres under load):
  - building the pyramid takes 16.9 s for 258,654 blocks (about 22 s on DuckDB);
  - a geometry-only overview tile takes 24–107 ms at p95, against 241–4,962 ms when its blocks are built per request;
  - an indicator tile takes at most 204 ms at p95 over z4–11 and 48 ms over z12–14, against the server tile budget of 300 ms and 150 ms (`26_FRONTEND_PERFORMANCE.md`). DuckDB: 199 ms and 98 ms.
- The values are the bake's: the contract tests decode both engines' indicator tiles and match the bake's overview export at every zoom.
- A data-preparation run takes longer by the build, which is seconds on a city and a minute or so at the loader's 250k-cell ceiling. On DuckDB the build's statements serialise with concurrent indicator writes, as the geometry tile exports already do.
- Two more partitioned, row-level-secured tables per project. They are derived, never migrated between editions, and dropped with the project.
- The 24-indicator bake cap becomes a performance choice rather than a correctness limit: an indicator past it paints from dynamic tiles.

## Alternatives considered

- **Rebake after each indicator.** About 50–90 s per bake on a metro, it is memory-heavy, and the gap between publish and paint remains.
- **One archive per indicator.** It encodes the same geometry up to 24 times, and the gap remains.
- **Square blocks with no dissolve** (quadbin style, as CARTO serves dynamic aggregations). It drops the geometry table, but changes how the map looks at overview zooms and needs a rebake. Revisit only if the stored pyramid proves costly.
- **A lazy build inside a tile request.** It would hold a request-gate slot and a pool connection for the whole build, starve concurrent tiles, and on DuckDB write under the process lock.
- **MapLibre Tile (MLT) encoding.** MLT 1.0 (January 2026) is MVT's successor, and MapLibre GL JS decodes it since 5.12. But neither PostGIS nor tippecanoe can write it yet. Deferred: only a source's `encoding` would change.
