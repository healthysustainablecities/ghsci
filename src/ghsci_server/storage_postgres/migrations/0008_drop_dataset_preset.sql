-- 0008 — drop @catalog@.dataset_preset (forward re-expression of #293).
--
-- #293 removed this table (and data_source.preset_id's foreign key onto it)
-- by editing the applied 0002 baseline in place. The baseline is restored
-- byte-for-byte; this migration carries the same change forward the legal
-- way, leaving preset_id as the plain TEXT column DuckDB always had.
-- IF EXISTS on both statements so databases created inside the edited
-- window (which never had the table or the constraint) apply cleanly.
--
-- The runs.kind enum trim from #293 is deliberately NOT re-expressed:
-- Postgres cannot drop enum values, and the Python-side RunKind validation
-- is the effective constraint on both engines.

ALTER TABLE @catalog@.data_source
    DROP CONSTRAINT IF EXISTS data_source_preset_id_fkey;

DROP TABLE IF EXISTS @catalog@.dataset_preset;
