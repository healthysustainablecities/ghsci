-- 0013_runs_tasks_artifacts.sql
-- Stage 1 DAG metadata: runs/tasks/artifacts (DuckDB)
BEGIN TRANSACTION;

CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY,                -- UUID
    project_id VARCHAR NOT NULL,               -- Active project id (string)
    requested_indicator_id VARCHAR NOT NULL,   -- Target indicator
    run_key VARCHAR NOT NULL,                  -- Deterministic hash for idempotency
    allow_duplicate BOOLEAN NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    status VARCHAR NOT NULL,                   -- queued/running/completed/failed/cancelled
    error VARCHAR,
    context VARCHAR                            -- JSON-encoded dict (region/crs snapshot)
);

CREATE INDEX IF NOT EXISTS idx_runs_project_created ON runs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

-- NOTE: we enforce uniqueness at (project_id, run_key). If duplicates are allowed,
-- orchestrator must generate a distinct run_key (e.g., salted) or bypass create_or_get.
CREATE UNIQUE INDEX IF NOT EXISTS uq_runs_project_run_key ON runs(project_id, run_key);


CREATE TABLE IF NOT EXISTS tasks (
    task_id VARCHAR PRIMARY KEY,               -- UUID
    run_id VARCHAR NOT NULL,
    indicator_id VARCHAR NOT NULL,
    job_id VARCHAR NOT NULL,
    cache_key VARCHAR NOT NULL,
    depends_on VARCHAR NOT NULL,               -- JSON list of upstream task_ids
    spec_version INTEGER NOT NULL DEFAULT 1,
    spec VARCHAR NOT NULL,                     -- JSON (parameters/layers)
    status VARCHAR NOT NULL,                   -- queued/enqueued/running/completed/failed/cancelled/blocked_failed
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    enqueued_at TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR
);

CREATE INDEX IF NOT EXISTS idx_tasks_run_id ON tasks(run_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status_enqueued ON tasks(status, enqueued_at);
CREATE INDEX IF NOT EXISTS idx_tasks_cache_key ON tasks(cache_key);
CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_job_id ON tasks(job_id);


CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id VARCHAR PRIMARY KEY,           -- UUID
    cache_key VARCHAR NOT NULL,                -- Deterministic key
    indicator_id VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    outputs VARCHAR NOT NULL,                  -- JSON mapping output_type -> path
    pointer VARCHAR,                           -- JSON optional internal pointer (e.g. geoparquet)
    metadata VARCHAR                           -- JSON optional metadata/provenance
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_artifacts_cache_key ON artifacts(cache_key);
CREATE INDEX IF NOT EXISTS idx_artifacts_indicator_id ON artifacts(indicator_id);

COMMIT;
