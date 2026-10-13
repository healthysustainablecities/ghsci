-- 0019 — the grid block pyramid: a project's overview blocks, stored.
--
-- WHY. Below PYRAMID_NATIVE_Z a grid tile is drawn as aggregate blocks, and the
-- dynamic tile route built every block on every request: project each cell's
-- centroid into Web Mercator, look up its population, dissolve the members.
-- On Rome's 172k cells that is 5–14 s for one whole-city tile. The blocks only
-- change when the grid, its population or the analysis region does, so they
-- are built once per such change and read thereafter.
--
-- WHAT. `grid_cell_block` keys each current grid cell to its finest block
-- (z11) and carries the two facts a block value needs: population, and whether
-- the cell is inside the reporting scope. `grid_block` holds every overview
-- block (z0–11), already dissolved in EPSG:3857, with the real id of its first
-- member, exactly as the PMTiles bake builds them. Both are keyed by a digest of
-- their inputs (`pyramid_key`); a project keeps one pyramid, replaced whole.
--
-- Derived data, rebuilt from curated rows and never edited in place: no foreign
-- keys (a project's partitions are dropped with it), partitioned like the
-- tables they derive from so that drop is a catalog operation.

CREATE TABLE @curated@.grid_cell_block (
    project_id  uuid NOT NULL,
    pyramid_key text NOT NULL,
    feature_id  uuid NOT NULL,
    kx          bigint NOT NULL,
    ky          bigint NOT NULL,
    population  double precision,
    in_scope    boolean NOT NULL
) PARTITION BY LIST (project_id);

CREATE TABLE @curated@.grid_block (
    project_id       uuid NOT NULL,
    pyramid_key      text NOT NULL,
    z                smallint NOT NULL,
    kx               bigint NOT NULL,
    ky               bigint NOT NULL,
    id               text NOT NULL,
    name             text,
    population_total double precision,
    geometry         geometry NOT NULL CHECK (ST_SRID(geometry) = 3857)
) PARTITION BY LIST (project_id);

-- The safety net 0011 explains: present, and kept empty.
CREATE TABLE @curated@.grid_cell_block_unassigned
    PARTITION OF @curated@.grid_cell_block DEFAULT;
CREATE TABLE @curated@.grid_block_unassigned
    PARTITION OF @curated@.grid_block DEFAULT;

DO $$
DECLARE
    project RECORD;
    suffix  TEXT;
    tbl     TEXT;
BEGIN
    FOR project IN SELECT id FROM @global@.projects LOOP
        suffix := replace(project.id::text, '-', '');
        FOREACH tbl IN ARRAY ARRAY['grid_cell_block', 'grid_block'] LOOP
            EXECUTE format(
                'CREATE TABLE @curated@.%I PARTITION OF @curated@.%I '
                'FOR VALUES IN (%L)', tbl || '_p' || suffix, tbl, project.id);
            EXECUTE format(
                'ALTER TABLE @curated@.%I SET ('
                'autovacuum_vacuum_scale_factor = 0.02, '
                'autovacuum_analyze_scale_factor = 0.05)', tbl || '_p' || suffix);
        END LOOP;
    END LOOP;
END $$;

ALTER TABLE @curated@.grid_cell_block_unassigned SET (
    autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.05);
ALTER TABLE @curated@.grid_block_unassigned SET (
    autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.05);

-- Written once per build, never updated: fillfactor 100, as 0012 explains.
ALTER TABLE @curated@.grid_cell_block ADD CONSTRAINT grid_cell_block_pkey
    PRIMARY KEY (project_id, pyramid_key, feature_id);
-- An overview tile's members: the cells under the blocks it draws.
CREATE INDEX ix_grid_cell_block_key
    ON @curated@.grid_cell_block (project_id, pyramid_key, kx, ky)
    WITH (fillfactor = 100);
ALTER TABLE @curated@.grid_block ADD CONSTRAINT grid_block_pkey
    PRIMARY KEY (project_id, pyramid_key, z, kx, ky);
CREATE INDEX gix_grid_block_geometry
    ON @curated@.grid_block USING gist (geometry);

ALTER TABLE @curated@.grid_cell_block ENABLE ROW LEVEL SECURITY;
ALTER TABLE @curated@.grid_block ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @curated@.grid_cell_block FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY tenant ON @curated@.grid_block FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));

GRANT SELECT, INSERT, UPDATE, DELETE ON
    @curated@.grid_cell_block, @curated@.grid_block
    TO ghsci_app;

-- The pyramid's partitions are ANALYZEd right after each build, by the runtime
-- role, so the statistics function 0015 added must accept them too. Same body;
-- only the list of tables grows.
CREATE OR REPLACE FUNCTION @global@.refresh_project_statistics(
    requested_project uuid, requested_table text
) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    principal text := NULLIF(current_setting('ghsci.principal', true), '');
    target_name text;
    target_oid oid;
BEGIN
    IF requested_table IS NULL OR requested_table NOT IN (
        'feature', 'observation', 'observation_lineage',
        'feature_relationship', 'indicator_result',
        'grid_cell_block', 'grid_block'
    ) THEN
        RAISE EXCEPTION 'unsupported statistics target' USING ERRCODE = '22023';
    END IF;

    -- Match migration 0006's project policy, including authenticated access to
    -- unowned projects. Hold ownership stable until this transaction finishes.
    PERFORM id FROM @global@.projects
    WHERE id = requested_project AND principal IS NOT NULL
      AND (owner_id = principal OR owner_id IS NULL)
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'project statistics access denied' USING ERRCODE = '42501';
    END IF;

    target_name := requested_table || '_p' || replace(requested_project::text, '-', '');
    SELECT child.oid INTO target_oid
    FROM pg_class child
    JOIN pg_namespace ns ON ns.oid = child.relnamespace
    JOIN pg_inherits inheritance ON inheritance.inhrelid = child.oid
    WHERE ns.nspname = '@curated@' AND child.relname = target_name
      AND child.relkind = 'r' AND child.relispartition
      AND inheritance.inhparent = to_regclass(format('%I.%I', '@curated@', requested_table));
    IF target_oid IS NULL THEN
        -- Never fall back to a shared default or the multi-tenant parent.
        RAISE EXCEPTION 'project statistics partition unavailable' USING ERRCODE = '55000';
    END IF;
    IF NOT pg_has_role(current_user, (SELECT relowner FROM pg_class WHERE oid = target_oid), 'USAGE') THEN
        RAISE EXCEPTION 'statistics function owner cannot maintain partition' USING ERRCODE = '42501';
    END IF;
    EXECUTE format('ANALYZE %I.%I', '@curated@', target_name);
END;
$$;

REVOKE ALL ON FUNCTION @global@.refresh_project_statistics(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @global@.refresh_project_statistics(uuid, text) TO ghsci_app;
