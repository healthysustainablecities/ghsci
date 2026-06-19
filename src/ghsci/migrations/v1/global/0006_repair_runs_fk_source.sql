-- Repair the ``runs`` foreign key corrupted by 0005's table rebuild.
--
-- 0005 added the (now-legacy) ``analysis`` run kind by creating the table as
-- ``runs_v2`` with the ``config_snapshot_id`` FK, then ``ALTER TABLE runs_v2
-- RENAME TO runs``. DuckDB v1.x does NOT rewrite a foreign key's internal
-- SOURCE-table name on rename, so it stayed ``runs_v2`` — and the matching
-- reverse dependency on ``project_config_snapshot`` stayed ``runs_v2`` too. Any
-- DELETE of a referenced ``project_config_snapshot`` row (e.g. deleting a project)
-- then fails: "Catalog Error: Table with name runs_v2 does not exist".
--
-- Two things must happen, and NEITHER may use ALTER ... RENAME (that is the exact
-- operation that corrupts the FK name):
--   1. Purge the dangling ``runs_v2`` reverse dependency on
--      ``project_config_snapshot``. Materialising a REAL table named ``runs_v2``
--      with the same FK and dropping it cleans the reverse edge (a plain
--      ``DROP TABLE`` of a directly-created table removes its dependency cleanly).
--   2. Recreate ``runs`` CREATED DIRECTLY under its final name so its FK source
--      name is ``runs``. Existing rows are preserved via a plain (FK-less) copy.
-- The CHECK still admits ``analysis`` so pre-existing rows copy through unchanged;
-- it is a legacy value no longer produced (see storage/interfaces/run.py).

DROP INDEX IF EXISTS ix_runs_project_created;
DROP INDEX IF EXISTS ix_runs_status;

-- Preserve existing rows in a plain table (no constraints) and drop the corrupt one.
CREATE TABLE runs_backup_0006 AS SELECT * FROM runs;
DROP TABLE runs;

-- Purge the dangling ``runs_v2`` reverse dependency on project_config_snapshot.
CREATE TABLE runs_v2 (
    id                  UUID PRIMARY KEY,
    config_snapshot_id  UUID REFERENCES project_config_snapshot(id)
);
DROP TABLE runs_v2;

-- Recreate runs directly under its final name → clean FK source name.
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
    CHECK (kind IN ('apply', 'partial_apply', 'indicator_only', 'report_only', 'analysis')),
    CHECK (status IN (
        'pending', 'running', 'succeeded',
        'partial_success', 'failed', 'cancelled'
    ))
);

INSERT INTO runs SELECT * FROM runs_backup_0006;
DROP TABLE runs_backup_0006;

CREATE INDEX IF NOT EXISTS ix_runs_project_created
    ON runs (project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_runs_status
    ON runs (status, created_at DESC);
