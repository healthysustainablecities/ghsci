-- DuckDB v1.x blocks UPDATEs on FK-referenced parents. The
-- orchestrator transitions ``runs.status`` (pending → running →
-- terminal) AFTER inserting child ``tasks`` rows, which DuckDB
-- rejects with "Constraint Error: ... still referenced by a foreign
-- key in a different table".
--
-- Same pattern as 0006_indicator_catalog.sql in the per-project DB
-- (``indicator_result.feature_id`` FK dropped for the same reason).
-- Integrity is enforced at the application layer:
-- ``DuckdbTaskRepository.bulk_insert_tasks`` and the orchestrator's
-- run-open path validate that every ``run_id`` exists in ``runs``
-- before inserting (single-process single-writer in v1, so the
-- check happens inside the same logical transaction the insert
-- rides on).
--
-- Forward-only and idempotent: DuckDB names FKs internally per
-- (table, column-list); the constraint syntax is "DROP CONSTRAINT
-- (...)" and the constraint name varies. Re-create the table
-- without the FK as the most reliable cross-version path.

CREATE TABLE IF NOT EXISTS tasks_no_fk (
    id                       UUID      PRIMARY KEY,
    run_id                   UUID      NOT NULL,
    kind                     TEXT      NOT NULL,
    node_ref                 TEXT      NOT NULL,
    depends_on_task_ids      JSON      NOT NULL DEFAULT '[]',
    status                   TEXT      NOT NULL,
    ingestion_run_id         UUID,
    indicator_result_set_id  UUID,
    report_run_id            UUID,
    started_at               TIMESTAMP,
    completed_at             TIMESTAMP,
    error                    TEXT,
    attempt                  INTEGER   NOT NULL DEFAULT 1,
    created_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (kind IN ('loader_step', 'indicator_compute', 'materialize')),
    CHECK (status IN (
        'pending', 'ready', 'running',
        'succeeded', 'failed', 'skipped', 'cancelled'
    ))
);

INSERT INTO tasks_no_fk SELECT * FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_no_fk RENAME TO tasks;

CREATE INDEX IF NOT EXISTS ix_tasks_run            ON tasks (run_id);
CREATE INDEX IF NOT EXISTS ix_tasks_status         ON tasks (status, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_tasks_status_started ON tasks (status, started_at);
