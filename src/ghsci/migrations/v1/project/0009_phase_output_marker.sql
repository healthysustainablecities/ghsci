-- Durable recovery envelope for cross-database phase publication.
--
-- The project DuckDB commit precedes the SQLite control-plane commit. This
-- marker contains every value the reconciler needs to finish publication
-- without reconstructing historical state from current code.

CREATE TABLE catalog.phase_output_marker (
    phase_output_id          UUID      PRIMARY KEY,
    workflow_run_id          UUID      NOT NULL,
    phase_run_id             UUID      NOT NULL,
    phase_key                TEXT      NOT NULL,
    scenario_id              UUID,
    scenario_key             TEXT      NOT NULL,
    generation               INTEGER   CHECK (generation IS NULL OR generation >= 1),
    input_fingerprint        TEXT      NOT NULL,
    semantic_fingerprint     TEXT,
    upstream_output_ids_json JSON      NOT NULL DEFAULT '[]',
    artifact_manifest_json   JSON      NOT NULL DEFAULT '{}',
    validation_result_json   JSON,
    invalidates_json         JSON      NOT NULL DEFAULT '[]',
    committed_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX ux_phase_output_marker_phase_run
    ON catalog.phase_output_marker (phase_run_id);

CREATE INDEX ix_phase_output_marker_workflow
    ON catalog.phase_output_marker (workflow_run_id);
