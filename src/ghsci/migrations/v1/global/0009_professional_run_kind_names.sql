-- Replace implementation-era run-kind names with domain language.
--
-- ``apply`` described neither the work nor its output, while ``indicator_only``
-- described the phase by exclusion.  The canonical vocabulary is now:
--
--   data_preparation          source acquisition, standardisation and curation
--   partial_data_preparation  reserved subset of data preparation
--   indicator_computation     indicator execution over prepared project data
--   report_generation         report rendering over computed results
--
-- ``analysis`` remains readable as a legacy value only; no current code creates
-- it. DuckDB cannot replace a CHECK constraint in place, so preserve the rows in
-- an unconstrained table and recreate ``runs`` directly under its final name.
-- Creating it directly (rather than ALTER TABLE ... RENAME) preserves the
-- config-snapshot FK source name; see 0006_repair_runs_fk_source.sql.

DROP INDEX IF EXISTS ix_runs_project_created;
DROP INDEX IF EXISTS ix_runs_status;

CREATE TABLE runs_backup_0009 AS SELECT * FROM runs;
DROP TABLE runs;

CREATE TABLE runs (
    id                  UUID      PRIMARY KEY,
    project_id          UUID      NOT NULL,
    config_snapshot_id  UUID      NOT NULL REFERENCES project_config_snapshot(id),
    kind                TEXT      NOT NULL,
    intent_json         JSON      NOT NULL,
    scenario_id         UUID,
    status              TEXT      NOT NULL,
    started_at          TIMESTAMP,
    completed_at        TIMESTAMP,
    error               TEXT,
    created_by          TEXT      NOT NULL,
    code_version        TEXT      NOT NULL,
    trace_context       TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (kind IN (
        'data_preparation',
        'partial_data_preparation',
        'indicator_computation',
        'report_generation',
        'analysis'
    )),
    CHECK (status IN (
        'pending', 'running', 'succeeded',
        'partial_success', 'failed', 'cancelled'
    ))
);

INSERT INTO runs
SELECT
    id,
    project_id,
    config_snapshot_id,
    CASE kind
        WHEN 'apply' THEN 'data_preparation'
        WHEN 'partial_apply' THEN 'partial_data_preparation'
        WHEN 'indicator_only' THEN 'indicator_computation'
        WHEN 'report_only' THEN 'report_generation'
        ELSE kind
    END,
    intent_json,
    scenario_id,
    status,
    started_at,
    completed_at,
    error,
    created_by,
    code_version,
    trace_context,
    created_at
FROM runs_backup_0009;

DROP TABLE runs_backup_0009;

CREATE INDEX IF NOT EXISTS ix_runs_project_created
    ON runs (project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_runs_status
    ON runs (status, created_at DESC);
