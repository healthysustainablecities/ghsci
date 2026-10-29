-- Trusted maintenance has its own login and explicit RLS policies, not owner
-- membership, BYPASSRLS, a magic principal value, or a user-settable GUC bypass.
-- Provision passwords separately; an existing role is never altered here.
DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('ghsci_maintenance_role', 0));
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ghsci_maintenance') THEN
        CREATE ROLE ghsci_maintenance LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END $$;

GRANT USAGE ON SCHEMA @global@, @catalog@, @curated@, @serving@ TO ghsci_maintenance;
GRANT SELECT ON ALL TABLES IN SCHEMA @serving@ TO ghsci_maintenance;
DO $$
DECLARE target record;
BEGIN
    FOR target IN
        SELECT n.nspname AS schema_name, c.relname AS table_name, c.relrowsecurity AS rls
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('@global@', '@catalog@', '@curated@')
          AND c.relkind IN ('r', 'p') AND NOT c.relispartition
    LOOP
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO ghsci_maintenance',
                       target.schema_name, target.table_name);
        IF target.rls THEN
            EXECUTE format('CREATE POLICY maintenance ON %I.%I TO ghsci_maintenance USING (true) WITH CHECK (true)',
                           target.schema_name, target.table_name);
        END IF;
    END LOOP;
END $$;
-- Runtime startup may read history but cannot rewrite or erase it.
REVOKE ALL ON TABLE @global@._migration FROM ghsci_app, ghsci_maintenance, PUBLIC;
GRANT SELECT ON TABLE @global@._migration TO ghsci_app, ghsci_maintenance;

CREATE OR REPLACE FUNCTION @global@.ensure_project_partitions(requested_project uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    principal text := NULLIF(current_setting('ghsci.principal', true), '');
    caller name := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user)::name;
    administrator boolean := pg_has_role(caller, current_user, 'MEMBER')
                             OR pg_has_role(caller, 'ghsci_maintenance', 'MEMBER');
    tbl text;
    target text;
BEGIN
    IF requested_project IS NULL THEN
        RAISE EXCEPTION 'project is required' USING ERRCODE = '22023';
    END IF;
    PERFORM id FROM @global@.projects
    WHERE id = requested_project AND (
        administrator OR (principal IS NOT NULL AND (owner_id = principal OR owner_id IS NULL))
    ) FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'partition creation access denied' USING ERRCODE = '42501';
    END IF;
    FOREACH tbl IN ARRAY ARRAY[
        'indicator_result', 'grid_cell_block', 'grid_block', 'observation_lineage',
        'observation', 'feature_relationship', 'feature'
    ] LOOP
        target := tbl || '_p' || replace(requested_project::text, '-', '');
        EXECUTE format('CREATE TABLE IF NOT EXISTS %I.%I PARTITION OF %I.%I FOR VALUES IN (%L)',
                       '@curated@', target, '@curated@', tbl, requested_project);
        IF NOT EXISTS (
            SELECT 1 FROM pg_inherits i
            WHERE i.inhrelid = to_regclass(format('%I.%I', '@curated@', target))
              AND i.inhparent = to_regclass(format('%I.%I', '@curated@', tbl))
        ) THEN
            RAISE EXCEPTION 'unexpected partition target' USING ERRCODE = '42501';
        END IF;
        EXECUTE format('REVOKE ALL PRIVILEGES ON TABLE %I.%I FROM ghsci_app, ghsci_maintenance, PUBLIC', '@curated@', target);
        EXECUTE format('ALTER TABLE %I.%I SET (autovacuum_vacuum_scale_factor=0.02, autovacuum_analyze_scale_factor=0.05)',
                       '@curated@', target);
    END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION @global@.ensure_project_partitions(uuid) TO ghsci_maintenance;

-- Serving pyramid writes need the same scoped statistics as canonical writes.
CREATE OR REPLACE FUNCTION @global@.refresh_project_statistics(
    requested_project uuid, requested_table text
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    principal text := NULLIF(current_setting('ghsci.principal', true), '');
    caller name := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user)::name;
    administrator boolean := pg_has_role(caller, current_user, 'MEMBER')
                             OR pg_has_role(caller, 'ghsci_maintenance', 'MEMBER');
    target_name text;
    target_oid oid;
BEGIN
    IF requested_table IS NULL OR requested_table NOT IN (
        'feature', 'observation', 'observation_lineage', 'feature_relationship',
        'indicator_result', 'grid_block', 'grid_cell_block'
    ) THEN
        RAISE EXCEPTION 'unsupported statistics target' USING ERRCODE = '22023';
    END IF;
    PERFORM id FROM @global@.projects
    WHERE id = requested_project AND (
        administrator OR (principal IS NOT NULL AND (owner_id = principal OR owner_id IS NULL))
    ) FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'project statistics access denied' USING ERRCODE = '42501';
    END IF;
    target_name := requested_table || '_p' || replace(requested_project::text, '-', '');
    SELECT child.oid INTO target_oid
    FROM pg_class child JOIN pg_namespace ns ON ns.oid=child.relnamespace
    JOIN pg_inherits i ON i.inhrelid=child.oid
    WHERE ns.nspname='@curated@' AND child.relname=target_name
      AND child.relkind='r' AND child.relispartition
      AND i.inhparent=to_regclass(format('%I.%I', '@curated@', requested_table));
    IF target_oid IS NULL THEN
        RAISE EXCEPTION 'project statistics partition unavailable' USING ERRCODE = '55000';
    END IF;
    IF NOT pg_has_role(current_user, (SELECT relowner FROM pg_class WHERE oid=target_oid), 'USAGE') THEN
        RAISE EXCEPTION 'statistics function owner cannot maintain partition' USING ERRCODE = '42501';
    END IF;
    EXECUTE format('ANALYZE %I.%I', '@curated@', target_name);
END $$;
GRANT EXECUTE ON FUNCTION @global@.refresh_project_statistics(uuid, text) TO ghsci_maintenance;

-- Only these fixed lifecycle operations run with ownership. The caller cannot
-- choose a relation, schema, statement or owner. All DDL and row deletion share
-- the caller's transaction; no success is inferred from RLS-hidden rows.
CREATE FUNCTION @global@.delete_project_data(requested_project uuid, keep_identity boolean, if_present boolean)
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
REVOKE ALL ON FUNCTION @global@.delete_project_data(uuid, boolean, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @global@.delete_project_data(uuid, boolean, boolean) TO ghsci_app, ghsci_maintenance;

CREATE FUNCTION @global@.purge_project_data()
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
        @curated@.grid_block, @curated@.grid_cell_block CASCADE;
END $$;
REVOKE ALL ON FUNCTION @global@.purge_project_data() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @global@.purge_project_data() TO ghsci_maintenance;
