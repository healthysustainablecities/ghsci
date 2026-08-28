-- Drop the two ingestion_run_id indexes on the largest tables.
--
-- 0002 creates an index on `ingestion_run_id` for every table that carries it.
-- That is right where the column is a foreign key: Postgres does not index the
-- referencing side, and an uncovered key turns every parent delete into a
-- sequential scan of the child. `catalog.file_asset`, `catalog.ingestion_quarantine`,
-- `curated.scenario_delta` and `catalog.input_generation` all declare
-- `REFERENCES @catalog@.ingestion_run(id)` and keep their indexes for exactly
-- that reason.
--
-- `curated.feature` and `curated.observation` are the exception, and 0002 says
-- so itself where it declares them: "[SAME] Lineage token, not an enforced
-- reference". Neither column carries a foreign key, so neither index has a
-- referential check to serve — and no read filters either table by
-- ingestion_run_id. The one predicate that mentions it is
-- `_retire_orphans`, which asks `ingestion_run_id <> ALL(...)`; a negated match
-- is not something a btree can answer, and the plan confirms it: a Seq Scan
-- with the comparison as a filter, `idx_scan = 0` on both indexes after a
-- 100k-row load plus that statement.
--
-- So these two are pure write amplification on the two tables that grow with
-- city size — an extra index maintained on every row of every bulk apply, for
-- a lookup nothing performs. The other four stay.
--
-- Reversible: recreating them is two CREATE INDEX statements, and nothing
-- depends on their existence.

DROP INDEX IF EXISTS @curated@.ix_feature_ingestion_run;
DROP INDEX IF EXISTS @curated@.ix_observation_ingestion_run;
