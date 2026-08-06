-- Complete recovery envelope for cross-database phase publication.
-- A marker must carry every value needed to finish the SQLite commit after a
-- crash; reconstructing scenario, lineage, validation, or invalidation from
-- live code can publish an old workflow under new semantics.
--
-- Added without column constraints, then backfilled. DuckDB rejects
-- `ADD COLUMN ... NOT NULL DEFAULT` outright ("Parser Error: Adding columns
-- with constraints not yet supported") — the same limitation that made the
-- `orchestrator_run_id` rename an edit to the original migration rather than an
-- additive one. NOT NULL buys nothing here anyway: the repository writes every
-- column on every insert and coerces a missing JSON value to its empty form on
-- read, so the constraint would only restate what the writer already
-- guarantees.

ALTER TABLE catalog.phase_output_marker ADD COLUMN scenario_id UUID;
ALTER TABLE catalog.phase_output_marker ADD COLUMN scenario_key TEXT;
ALTER TABLE catalog.phase_output_marker ADD COLUMN generation INTEGER;
ALTER TABLE catalog.phase_output_marker ADD COLUMN upstream_output_ids_json JSON;
ALTER TABLE catalog.phase_output_marker ADD COLUMN validation_result_json JSON;
ALTER TABLE catalog.phase_output_marker ADD COLUMN invalidates_json JSON;

-- Markers written before this migration carry the baseline scenario and no
-- lineage. `scenario_key` is the discriminator the control plane's uniqueness
-- hangs off (ADR D15), so it has to read back as '' rather than NULL.
UPDATE catalog.phase_output_marker
SET scenario_key = COALESCE(scenario_key, ''),
    upstream_output_ids_json = COALESCE(upstream_output_ids_json, '[]'),
    invalidates_json = COALESCE(invalidates_json, '[]');
