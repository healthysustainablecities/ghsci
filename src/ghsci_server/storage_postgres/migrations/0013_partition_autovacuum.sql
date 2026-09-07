-- 0013 — autovacuum thresholds on the partitions 0011 created.
--
-- 0012 put these settings in `create_project_partitions`, which is the path a
-- NEW project takes. The partitions that already existed came from 0011's own
-- loop, which does not set them — so the two paths disagreed, and every
-- partition predating this migration ran on the defaults. Verification on the
-- deployment caught it: `reloptions` was `(none)` on every partition.
--
-- WHY THESE NUMBERS. The default vacuums at 20% dead tuples, which suits a table
-- written continuously in small amounts. An apply rewrites a project's rows in
-- bulk and the data is then read — so a fifth of a partition would sit dead, and
-- stay dead, through all the read traffic that follows, with the visibility map
-- stale enough to deny index-only scans and the planner's statistics describing
-- the previous apply.
--
-- WHY ON THE PARTITION. Reloptions are per-relation and a partition inherits
-- none from its parent, so the same statement against `@curated@.feature` would
-- apply to nothing that holds rows.
--
-- Derived from the catalog rather than named: partitions are per project and
-- cannot be listed in a migration. `relkind = 'r'` keeps this to the tables —
-- partitioned indexes are also `relispartition` and take no autovacuum settings.

DO $$
DECLARE
    part RECORD;
BEGIN
    FOR part IN
        SELECT child.oid::regclass AS partition
        FROM pg_inherits i
        JOIN pg_class child  ON child.oid  = i.inhrelid
        JOIN pg_class parent ON parent.oid = i.inhparent
        JOIN pg_namespace n  ON n.oid      = parent.relnamespace
        WHERE child.relkind = 'r'
          AND n.nspname = '@curated@'
          AND parent.relname IN (
              'feature', 'observation', 'observation_lineage',
              'feature_relationship', 'indicator_result'
          )
    LOOP
        EXECUTE format(
            'ALTER TABLE %s SET ('
            'autovacuum_vacuum_scale_factor = 0.02, '
            'autovacuum_analyze_scale_factor = 0.05)',
            part.partition
        );
    END LOOP;
END $$;

-- Partitions created from here on get the same settings from
-- `storage_postgres/_partitions.py::create_project_partitions`, and
-- `test_every_partition_carries_the_autovacuum_thresholds` fails if either path
-- stops applying them — which is the drift this migration exists to repair.
