-- Runtime queries must enter through RLS-protected parents. Policies on a
-- partitioned table are not applied to SQL that names a child directly.
-- Existing default privileges granted DML on those unprotected children.
DO $$
DECLARE child record;
BEGIN
    FOR child IN
        SELECT ns.nspname AS schema_name, c.relname AS table_name
        FROM pg_inherits i
        JOIN pg_class p ON p.oid = i.inhparent
        JOIN pg_namespace pn ON pn.oid = p.relnamespace
        JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace ns ON ns.oid = c.relnamespace
        WHERE pn.nspname = '@curated@' AND p.relname IN (
            'feature', 'observation', 'observation_lineage',
            'feature_relationship', 'indicator_result', 'grid_block', 'grid_cell_block'
        )
    LOOP
        EXECUTE format('REVOKE ALL PRIVILEGES ON TABLE %I.%I FROM ghsci_app, PUBLIC',
                       child.schema_name, child.table_name);
    END LOOP;
END $$;
