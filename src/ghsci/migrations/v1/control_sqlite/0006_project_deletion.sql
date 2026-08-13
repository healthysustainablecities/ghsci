-- Resumable project deletion. See docs/architecture/21_MULTI_USER.md §7.2.
--
-- Deletion spans DuckDB (authoritative), the filesystem and this control plane,
-- so it cannot be one transaction. The ledger is what makes a crash resumable:
-- the authoritative `projects` row is destroyed early, so after a crash there
-- is nothing left to enumerate from, and the database, artifacts and mirror
-- rows would be orphaned permanently. Same shape as
-- `ownership_transfer_operation` in 0005, for the same reason.
--
-- Same conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits, INTEGER 0/1 booleans, no
-- triggers (the migration splitter cannot parse a CREATE TRIGGER body).

-- NO FOREIGN KEY from `project_id` to `projects`, deliberately. This ledger
-- outlives its target: a CASCADE would destroy the operation row during the
-- very stage that deletes the mirror, and a RESTRICT would block that stage
-- outright. The column is a plain identifier, and the status resource stays
-- readable after the project is gone — which is the whole point of recording
-- the operation in the first place.
CREATE TABLE project_deletion_operation (
    id               TEXT NOT NULL PRIMARY KEY,
    project_id       TEXT NOT NULL,
    -- Retrying a DELETE must return the SAME operation, never open a second
    -- one: two ledgers over one project would each believe they owned it.
    idempotency_key  TEXT NOT NULL UNIQUE,
    -- Who asked, so the status resource can be authorized after the project it
    -- names no longer exists. NOT a foreign key and NULL for the offline
    -- cleanup command, which runs with no session at all. The owner check on
    -- `DELETE` already happened; this is only what makes the follow-up
    -- readable by the same person and nobody else.
    requested_by     TEXT,
    -- Advancement order. `directory` runs with the project claim RELEASED —
    -- `remove_project_storage_if_present` leaves the two flock sidecars
    -- because the caller is holding them, and unlinking a locked file leaves
    -- the holder locking an unnamed inode. The mirror goes last so a busy
    -- project still reads as busy (`assert_not_busy` reads control-plane rows)
    -- for as long as its files exist.
    stage            TEXT NOT NULL DEFAULT 'pending'
        CHECK (stage IN (
            'pending', 'global_records', 'storage', 'directory',
            'control_records', 'verified', 'done', 'failed'
        )),
    attempts         INTEGER NOT NULL DEFAULT 0,
    -- Backoff. NULL means eligible now; the reconciler orders on it.
    next_attempt_at  TEXT,
    -- `retryable` backs off and retries, `blocked` (a workflow is running)
    -- polls slowly, `terminal` stops -- a permanent EACCES must not spin
    -- every two seconds forever.
    error_category   TEXT
        CHECK (error_category IS NULL
               OR error_category IN ('retryable', 'terminal', 'blocked')),
    -- A safe message. Never a raw traceback: this is served to an admin UI.
    error_message    TEXT,
    -- Advancement claim, same compare-and-set as `workflow_runs.advance_token`.
    -- `boot_id` is what lets startup tell a claim left by a dead process from
    -- one a live process still holds; it is NOT what keeps the API out of an
    -- offline cleanup -- the exclusive lifecycle lock does that.
    claim_token      TEXT,
    boot_id          TEXT,
    claimed_at       TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    completed_at     TEXT
) STRICT;

-- The reconciler's claim query: eligible work, oldest first.
CREATE INDEX ix_project_deletion_operation_pending
    ON project_deletion_operation (stage, next_attempt_at);

-- "Is this project already being deleted?" on the request path.
CREATE INDEX ix_project_deletion_operation_project
    ON project_deletion_operation (project_id, created_at DESC);

-- Per-stage record, so a stuck or failed operation says WHICH step is stuck
-- and how often it has been tried, rather than only that the operation is.
-- Cascades from the operation, which is the durable root here -- unlike the
-- project, which is what this whole ledger is designed to survive.
CREATE TABLE project_deletion_stage (
    operation_id  TEXT NOT NULL
        REFERENCES project_deletion_operation(id) ON DELETE CASCADE,
    stage         TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    -- What `verify_project_absent` still found, when it found anything.
    remainder     TEXT,
    error_message TEXT,
    started_at    TEXT NOT NULL,
    completed_at  TEXT,
    PRIMARY KEY (operation_id, stage)
) STRICT;
