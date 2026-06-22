-- Add the unified analysis workflow run kind.
--
-- DuckDB cannot alter CHECK constraints in place, so rebuild ``runs`` with the
-- expanded closed enum while preserving existing rows and indexes.

CREATE TABLE IF NOT EXISTS runs_v2 (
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
    CHECK (kind IN ('apply', 'partial_apply', 'indicator_only', 'report_only', 'analysis')),
    CHECK (status IN (
        'pending', 'running', 'succeeded',
        'partial_success', 'failed', 'cancelled'
    ))
);

INSERT INTO runs_v2
SELECT * FROM runs;

DROP TABLE runs;
ALTER TABLE runs_v2 RENAME TO runs;

CREATE INDEX IF NOT EXISTS ix_runs_project_created
    ON runs (project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_runs_status
    ON runs (status, created_at DESC);
