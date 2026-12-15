-- migration-lint: destructive drop-table, drop-index -- the grid pyramid (0016) is retired: value rasters (ADR 0027) replaced it and nothing reads it.
--
-- 0019 — drop the grid block pyramid 0016 created. Derived data, rebuilt from
-- nothing now: map tiles read the per-run value COGs instead. IF EXISTS so a
-- database that never had the pyramid applies cleanly.

DROP INDEX IF EXISTS curated.rt_grid_block_geometry;
DROP TABLE IF EXISTS curated.grid_block;
DROP TABLE IF EXISTS curated.grid_cell_block;
