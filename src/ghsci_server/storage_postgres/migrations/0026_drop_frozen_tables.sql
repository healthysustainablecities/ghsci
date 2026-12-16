-- migration-lint: destructive drop-table, drop-column, drop-object -- the control plane owns projects since ADR 0026; no code reads or writes these frozen tables and columns
-- 0026 — drop what ADR 0026 left frozen; the anchor keeps only id and owner.
--
-- The Postgres half of src/ghsci/migrations/v1/global/0005_drop_frozen_tables.sql.
-- Projects, drafts, snapshots, runs, tasks and incidents live in the control
-- plane. `projects` stays as the anchor the data tables' foreign keys,
-- partitions and row-level security hang off: id, owner_id, created_at.
--
-- The two lifecycle functions from 0024 name the dropped tables, and plpgsql
-- resolves names only at call time, so they are replaced first without them.
-- CREATE OR REPLACE keeps their owner and grants. `keep_identity` still
-- decides whether a reset keeps the anchor and its partitions.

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
    FOREACH tbl IN ARRAY ARRAY[
        'indicator_result', 'grid_cell_block', 'grid_block', 'observation_lineage',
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
        '@curated@.scenario_delta', '@curated@.indicator_result_generation_member',
        '@curated@.indicator_result_publication', '@curated@.indicator_result_generation',
        '@curated@.indicator_result_set', '@curated@.report_run',
        '@catalog@.ingestion_quarantine', '@catalog@.loader_output_manifest',
        '@catalog@.input_generation', '@catalog@.phase_output_marker',
        '@global@.project_layers_manifest',
        '@catalog@.file_asset', '@catalog@.ingestion_run', '@catalog@.scenario',
        '@curated@.feature_type', '@catalog@.data_source'
    ] LOOP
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
        'indicator_result', 'grid_cell_block', 'grid_block', 'observation_lineage',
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
    TRUNCATE @global@.projects, @global@.project_layers_manifest,
        @catalog@.data_source, @catalog@.ingestion_run, @catalog@.ingestion_quarantine,
        @catalog@.file_asset, @catalog@.scenario, @catalog@.phase_output_marker,
        @catalog@.loader_output_manifest, @catalog@.input_generation,
        @curated@.feature_type, @curated@.feature, @curated@.observation,
        @curated@.observation_lineage, @curated@.feature_relationship,
        @curated@.scenario_delta, @curated@.indicator_result_set, @curated@.indicator_result,
        @curated@.indicator_result_generation, @curated@.indicator_result_generation_member,
        @curated@.indicator_result_publication, @curated@.report_run,
        @curated@.grid_block, @curated@.grid_cell_block CASCADE;
END $$;

-- Children first: `tasks` references `runs`, `runs` references
-- `project_config_snapshot`.
DROP TABLE @global@.tasks;
DROP TABLE @global@.runs;
DROP TABLE @global@.incidents;
DROP TABLE @global@.project_config_snapshot;

DROP TYPE @global@.run_kind;
DROP TYPE @global@.run_status;
DROP TYPE @global@.task_kind;
DROP TYPE @global@.task_status;
DROP TYPE @global@.incident_severity;
DROP TYPE @global@.config_source;

-- The unique indexes on (owner, codename) and (owner, idempotency key) go with
-- their columns; `ix_projects_owner` stays.
ALTER TABLE @global@.projects
    DROP COLUMN codename,
    DROP COLUMN name,
    DROP COLUMN draft_config_json,
    DROP COLUMN origin_template_id,
    DROP COLUMN origin_template_version,
    DROP COLUMN origin_template_hash,
    DROP COLUMN creation_idempotency_key,
    DROP COLUMN creation_request_fingerprint;
