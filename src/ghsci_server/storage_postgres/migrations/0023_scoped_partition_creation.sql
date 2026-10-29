-- Project creation needs DDL; API logins must not receive schema CREATE or
-- ownership. A narrow operation owns the fixed partition inventory.
CREATE FUNCTION @global@.ensure_project_partitions(requested_project uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    principal text := NULLIF(current_setting('ghsci.principal', true), '');
    caller name := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user)::name;
    administrator boolean := pg_has_role(caller, current_user, 'MEMBER');
    tbl text;
    target text;
BEGIN
    IF requested_project IS NULL THEN
        RAISE EXCEPTION 'project is required' USING ERRCODE = '22023';
    END IF;
    -- SET ROLE callers are checked as that role, not their session login.
    -- Keep the managed owner's path; runtime callers follow project RLS.
    PERFORM id FROM @global@.projects
    WHERE id = requested_project AND (
        administrator OR (principal IS NOT NULL AND (owner_id = principal OR owner_id IS NULL))
    ) FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'partition creation access denied' USING ERRCODE = '42501';
    END IF;
    -- Match the lifecycle's child-first lock order, including concurrent
    -- creation/deletion of different projects sharing these parents.
    FOREACH tbl IN ARRAY ARRAY[
        'indicator_result', 'grid_cell_block', 'grid_block', 'observation_lineage',
        'observation', 'feature_relationship', 'feature'
    ] LOOP
        target := tbl || '_p' || replace(requested_project::text, '-', '');
        EXECUTE format(
            'CREATE TABLE IF NOT EXISTS %I.%I PARTITION OF %I.%I FOR VALUES IN (%L)',
            '@curated@', target, '@curated@', tbl, requested_project
        );
        IF NOT EXISTS (
            SELECT 1 FROM pg_inherits i
            WHERE i.inhrelid = to_regclass(format('%I.%I', '@curated@', target))
              AND i.inhparent = to_regclass(format('%I.%I', '@curated@', tbl))
        ) THEN
            RAISE EXCEPTION 'unexpected partition target' USING ERRCODE = '42501';
        END IF;
        EXECUTE format('REVOKE ALL PRIVILEGES ON TABLE %I.%I FROM ghsci_app, PUBLIC', '@curated@', target);
        EXECUTE format(
            'ALTER TABLE %I.%I SET (autovacuum_vacuum_scale_factor=0.02, autovacuum_analyze_scale_factor=0.05)',
            '@curated@', target
        );
    END LOOP;
END $$;
REVOKE ALL ON FUNCTION @global@.ensure_project_partitions(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @global@.ensure_project_partitions(uuid) TO ghsci_app;
