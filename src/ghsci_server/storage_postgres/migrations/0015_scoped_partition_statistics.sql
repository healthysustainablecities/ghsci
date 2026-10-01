-- The runtime role cannot ANALYZE: PostgreSQL warns and silently skips it.
-- Permit only statistics refresh of an authorized project's own partition,
-- not general MAINTAIN, ownership, DDL or an RLS bypass for application SQL.
CREATE FUNCTION @global@.refresh_project_statistics(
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
        'feature_relationship', 'indicator_result'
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
