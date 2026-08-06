-- Incidents: the durable record of WHY a run failed.
--
-- Lives in the GLOBAL database, not the per-project one, and that is the whole
-- point: the failure this table exists to describe is one that can leave the
-- project database unreadable. A diagnosis stored inside the thing that broke
-- is not a diagnosis.
--
-- It also outlives recovery. ``reset_project`` deletes the project's runs and
-- tasks, so after a rebuild the incident is the ONLY remaining record that the
-- rebuild was necessary — which is why the reset path deliberately preserves
-- this table while clearing the others.
--
-- NO FOREIGN KEYS to runs/tasks, deliberately. DuckDB v1.x rejects UPDATEs on a
-- row referenced by a foreign key ("Constraint Error: ... still referenced by a
-- foreign key in a different table"), and the orchestrator transitions
-- runs.status and tasks.status constantly. 0002_drop_task_run_fk.sql exists
-- because that exact combination broke before; re-adding a reference here would
-- reintroduce it. Integrity is enforced at the repository layer, and orphaned
-- run_id values after a reset are expected rather than exceptional.
--
-- Plain indexes are safe here even though 0002_features_and_observations.sql
-- forbids ART secondary indexes on curated tables: that prohibition is about
-- DuckDB's index maintenance fatal-aborting on retire-then-insert churn, and
-- this table is APPEND-ONLY — rows are inserted once and never updated.
CREATE TABLE IF NOT EXISTS incidents (
    id                      UUID      PRIMARY KEY,
    project_id              UUID      NOT NULL,
    -- NULL for project-scoped incidents: the indicator route resolves
    -- schedulability BEFORE opening a run row (an empty set is a client-visible
    -- 422, not a failed run), so a genuine failure there has no run to hang off.
    run_id                  UUID,
    -- NULL for run-scoped incidents: a worker that dies without reporting fails
    -- SEVERAL tasks at once, and one crash record cannot be task-scoped to all
    -- of them.
    task_id                 UUID,
    occurred_at             TIMESTAMP NOT NULL,
    severity                TEXT      NOT NULL,
    error_code              TEXT      NOT NULL,
    error_subtype           TEXT,
    component               TEXT      NOT NULL,
    operation               TEXT      NOT NULL,
    user_message            TEXT      NOT NULL,
    technical_summary       TEXT      NOT NULL,
    retryable               BOOLEAN   NOT NULL,
    database_invalidated    BOOLEAN   NOT NULL,
    code_version            TEXT      NOT NULL,
    runtime_versions_json   JSON      NOT NULL,
    diagnostic_context_json JSON      NOT NULL,
    log_artifact_uri        TEXT,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (severity IN ('error', 'fatal'))
);

CREATE INDEX IF NOT EXISTS ix_incidents_project ON incidents (project_id);
CREATE INDEX IF NOT EXISTS ix_incidents_run ON incidents (run_id);
