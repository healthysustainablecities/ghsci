-- migration-lint: destructive delete-rows, truncate -- values on the grid become raster files (ADR 0028) and existing projects are run again, as the owner accepted.
--
-- 0027 — the records of the grid, of its input layers and of its results. The values are in
-- `artifacts/{project}/grid/{digest}.tif`; these rows say which file is current.

-- One row per project: the lattice the squares' `row` and `col` count in, and the
-- digest of the lattice and the squares.
CREATE TABLE @curated@.grid (
    project_id      UUID  NOT NULL PRIMARY KEY REFERENCES @global@.projects(id),
    crs             TEXT  NOT NULL,
    transform_json  JSONB NOT NULL,
    grid_digest     TEXT  NOT NULL
);

-- `source_id` and `ingestion_run_id` are lineage tokens, not enforced references.
CREATE TABLE @curated@.grid_input (
    project_id        UUID        NOT NULL REFERENCES @global@.projects(id),
    attribute_key     TEXT        NOT NULL,
    digest            TEXT        NOT NULL,
    grid_digest       TEXT        NOT NULL,
    unit              TEXT,
    lineage_json      JSONB       NOT NULL,
    source_id         UUID        NOT NULL,
    ingestion_run_id  UUID        NOT NULL,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (project_id, attribute_key)
);

ALTER TABLE @curated@.grid ENABLE ROW LEVEL SECURITY;
ALTER TABLE @curated@.grid_input ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @curated@.grid FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY tenant ON @curated@.grid_input FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY maintenance ON @curated@.grid TO ghsci_maintenance
    USING (true) WITH CHECK (true);
CREATE POLICY maintenance ON @curated@.grid_input TO ghsci_maintenance
    USING (true) WITH CHECK (true);
GRANT SELECT, INSERT, UPDATE, DELETE ON @curated@.grid, @curated@.grid_input
    TO ghsci_app, ghsci_maintenance;

-- The lineage goes with its observation (ON DELETE CASCADE).
DELETE FROM @curated@.observation o USING @curated@.feature f
WHERE f.project_id = o.project_id AND f.id = o.feature_id
  AND f.type_slug = 'grid_cell';
-- A square's copy of its population.
UPDATE @curated@.feature SET attributes_json = attributes_json - 'population_total'
WHERE type_slug = 'grid_cell' AND attributes_json ? 'population_total';

-- With its manifest a step would be judged current with no layer stored.
DELETE FROM @catalog@.loader_output_manifest;

-- A result on the grid is a layer too, and its set names the file. Every stored result
-- goes: nearly all are made from the grid's, and a publication is whole or not at all.
TRUNCATE @curated@.indicator_result_publication,
    @curated@.indicator_result_generation_member, @curated@.indicator_result_generation,
    @curated@.indicator_result, @curated@.indicator_result_set;

-- Both set for a succeeded set on the grid that stored values, else neither.
ALTER TABLE @curated@.indicator_result_set
    ADD COLUMN grid_layer_digest TEXT, ADD COLUMN grid_digest TEXT;

-- 0009's view again: its `*` was read when it was made.
CREATE OR REPLACE VIEW @serving@.indicator_result_set_v
WITH (security_invoker = true) AS
SELECT result.*
FROM @curated@.indicator_result_publication publication
JOIN @curated@.indicator_result_generation_member member
  ON member.project_id = publication.project_id
 AND member.generation_id = publication.generation_id
JOIN @curated@.indicator_result_set result
  ON result.project_id = member.project_id
 AND result.id = member.result_set_id
WHERE result.status = 'succeeded';

-- 0026's two functions, unchanged but for the two tables.
-- Only these fixed lifecycle operations run with ownership. The caller cannot
-- choose a relation, schema, statement or owner. All DDL and row deletion share
-- the caller's transaction; no success is inferred from RLS-hidden rows.
CREATE OR REPLACE FUNCTION @global@.delete_project_data(requested_project uuid, keep_identity boolean, if_present boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    principal text := NULLIF(current_setting('ghsci.principal', true), '');
    caller name := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user)::name;
    administrator boolean := pg_has_role(caller, current_user, 'MEMBER')
                             OR pg_has_role(caller, 'ghsci_maintenance', 'MEMBER');
    project_owner text;
    existed boolean;
    tbl text;
    target text;
BEGIN
    IF requested_project IS NULL OR keep_identity IS NULL OR if_present IS NULL THEN
        RAISE EXCEPTION 'lifecycle arguments are required' USING ERRCODE = '22023';
    END IF;
    IF NOT administrator AND principal IS NULL THEN
        RAISE EXCEPTION 'project lifecycle access denied' USING ERRCODE = '42501';
    END IF;
    SELECT owner_id INTO project_owner FROM @global@.projects WHERE id = requested_project FOR UPDATE;
    existed := FOUND;
    IF NOT administrator AND project_owner IS NOT NULL AND project_owner <> principal THEN
        RAISE EXCEPTION 'project lifecycle access denied' USING ERRCODE = '42501';
    END IF;
    IF NOT existed AND NOT if_present THEN
        RAISE EXCEPTION 'project does not exist' USING ERRCODE = 'P0002';
    END IF;
    IF NOT existed AND NOT administrator THEN
        -- No surviving ownership record means no proof an application caller
        -- may clean up orphaned rows. Only trusted maintenance does that.
        RETURN false;
    END IF;
    DELETE FROM @global@.tasks WHERE run_id IN (SELECT id FROM @global@.runs WHERE project_id = requested_project);
    FOREACH tbl IN ARRAY ARRAY[
        'indicator_result', 'observation_lineage',
        'observation', 'feature_relationship', 'feature'
    ] LOOP
        target := tbl || '_p' || replace(requested_project::text, '-', '');
        IF to_regclass(format('%I.%I', '@curated@', target)) IS NOT NULL THEN
            IF NOT EXISTS (
                SELECT 1 FROM pg_inherits i
                WHERE i.inhrelid = to_regclass(format('%I.%I', '@curated@', target))
                  AND i.inhparent = to_regclass(format('%I.%I', '@curated@', tbl))
            ) THEN
                RAISE EXCEPTION 'unexpected partition target' USING ERRCODE = '42501';
            END IF;
            -- DETACH preserves the parent foreign keys for other projects.
            -- CASCADE would silently remove those constraints deployment-wide.
            EXECUTE format('ALTER TABLE %I.%I DETACH PARTITION %I.%I', '@curated@', tbl, '@curated@', target);
            EXECUTE format('DROP TABLE %I.%I', '@curated@', target);
        END IF;
    END LOOP;
    FOREACH target IN ARRAY ARRAY[
        '@curated@.grid_input', '@curated@.grid',
        '@curated@.scenario_delta', '@curated@.indicator_result_generation_member',
        '@curated@.indicator_result_publication', '@curated@.indicator_result_generation',
        '@curated@.indicator_result_set', '@curated@.report_run',
        '@catalog@.ingestion_quarantine', '@catalog@.loader_output_manifest',
        '@catalog@.input_generation', '@catalog@.phase_output_marker',
        '@global@.project_layers_manifest', '@global@.incidents', '@global@.runs',
        '@catalog@.file_asset', '@catalog@.ingestion_run', '@catalog@.scenario',
        '@curated@.feature_type', '@catalog@.data_source', '@global@.project_config_snapshot'
    ] LOOP
        IF keep_identity AND target IN ('@global@.incidents', '@global@.project_config_snapshot') THEN
            CONTINUE;
        END IF;
        EXECUTE format('DELETE FROM %s WHERE project_id = $1', target) USING requested_project;
    END LOOP;
    IF keep_identity AND existed THEN
        PERFORM @global@.ensure_project_partitions(requested_project);
    ELSE
        DELETE FROM @global@.projects WHERE id = requested_project;
    END IF;
    RETURN existed;
END $$;

CREATE OR REPLACE FUNCTION @global@.purge_project_data()
RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    caller name := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user)::name;
    tbl text;
    child record;
BEGIN
    IF NOT pg_has_role(caller, current_user, 'MEMBER')
       AND NOT pg_has_role(caller, 'ghsci_maintenance', 'MEMBER') THEN
        RAISE EXCEPTION 'deployment maintenance access denied' USING ERRCODE = '42501';
    END IF;
    FOREACH tbl IN ARRAY ARRAY[
        'indicator_result', 'observation_lineage',
        'observation', 'feature_relationship', 'feature'
    ] LOOP
        FOR child IN
            SELECT n.nspname, c.relname FROM pg_inherits i
            JOIN pg_class c ON c.oid=i.inhrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE i.inhparent=to_regclass(format('%I.%I', '@curated@', tbl))
              AND pg_get_expr(c.relpartbound, c.oid) <> 'DEFAULT'
            ORDER BY c.relname
        LOOP
            EXECUTE format('ALTER TABLE %I.%I DETACH PARTITION %I.%I', '@curated@', tbl, child.nspname, child.relname);
            EXECUTE format('DROP TABLE %I.%I', child.nspname, child.relname);
        END LOOP;
    END LOOP;
    TRUNCATE @global@.projects, @global@.tasks, @global@.runs,
        @global@.project_config_snapshot, @global@.incidents, @global@.project_layers_manifest,
        @catalog@.data_source, @catalog@.ingestion_run, @catalog@.ingestion_quarantine,
        @catalog@.file_asset, @catalog@.scenario, @catalog@.phase_output_marker,
        @catalog@.loader_output_manifest, @catalog@.input_generation,
        @curated@.feature_type, @curated@.feature, @curated@.observation,
        @curated@.observation_lineage, @curated@.feature_relationship,
        @curated@.scenario_delta, @curated@.indicator_result_set, @curated@.indicator_result,
        @curated@.indicator_result_generation, @curated@.indicator_result_generation_member,
        @curated@.indicator_result_publication, @curated@.report_run,
        @curated@.grid, @curated@.grid_input CASCADE;
END $$;
