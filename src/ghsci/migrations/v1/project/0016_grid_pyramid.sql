-- 0016 — the grid block pyramid: a project's overview blocks, stored.
--
-- Below PYRAMID_NATIVE_Z a grid tile is drawn as aggregate blocks, and the
-- dynamic tile route built every block on every request. The blocks change only
-- when the grid, its population or the analysis region does, so they are built
-- once per such change and read thereafter. Twin of the Postgres edition's
-- 0019; this database holds one project, so neither table carries project_id.
--
-- `grid_cell_block` keys each current grid cell to its finest block (z11) with
-- its population and whether it is inside the reporting scope. `grid_block`
-- holds every overview block (z0–11), dissolved in EPSG:3857, with the real id
-- of its first member. Both are keyed by a digest of their inputs
-- (`pyramid_key`); a project keeps one pyramid, replaced whole.
--
-- No primary keys: a rebuild deletes and reinserts, and 0002 records why ART
-- indexes on delete/reinsert tables are unsafe here. RTREE is.

CREATE TABLE curated.grid_cell_block (
    pyramid_key TEXT NOT NULL,
    feature_id  UUID NOT NULL,
    kx          BIGINT NOT NULL,
    ky          BIGINT NOT NULL,
    population  DOUBLE,
    in_scope    BOOLEAN NOT NULL
);

CREATE TABLE curated.grid_block (
    pyramid_key      TEXT NOT NULL,
    z                SMALLINT NOT NULL,
    kx               BIGINT NOT NULL,
    ky               BIGINT NOT NULL,
    id               TEXT NOT NULL,
    name             TEXT,
    population_total DOUBLE,
    geometry         GEOMETRY NOT NULL
);

CREATE INDEX rt_grid_block_geometry ON curated.grid_block USING RTREE (geometry);
