-- Durable account deletion (21_MULTI_USER.md §7.2).
--
-- Deleting an account destroys projects, project databases, artifacts, uploads
-- and finally the identity itself, across three storage tiers and the
-- filesystem. That cannot be one transaction, and it cannot be redone from
-- scratch after a crash either: the identity row is the enumeration key, and
-- the last stage deletes it.
--
-- So the captured project-id set is written DOWN, at freeze time, before
-- anything is destroyed. After a crash the operation still knows exactly which
-- projects it was deleting — including ones whose rows are already gone.
--
-- A half-deleted account cannot be un-deleted, so there is no cancel: the
-- ledger records progress, never intent to stop.
--
-- Same conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits, INTEGER 0/1 booleans.

CREATE TABLE auth_user_deletion_operation (
    id               TEXT NOT NULL PRIMARY KEY,
    -- NO FOREIGN KEY to auth_user, deliberately. The identity is deleted as
    -- the FINAL stage, so a CASCADE would erase this row at the exact moment
    -- the operation completed — losing the record precisely when it becomes
    -- the only evidence the account ever existed. A RESTRICT would instead
    -- block the deletion it exists to describe. Plain column.
    target_user_id   TEXT NOT NULL,
    -- Kept for the audit trail after the address itself is anonymized, so
    -- "who was this" has an answer that is not the email.
    target_email_hint TEXT,
    -- The administrator who asked. SET NULL rather than CASCADE: deleting an
    -- admin must not erase the record of accounts they closed.
    actor_user_id    TEXT REFERENCES auth_user(id) ON DELETE SET NULL,
    -- frozen → projects_deleted → uploads_removed → done; plus failed.
    -- `frozen` is already destructive to sessions and invites, which is why it
    -- is the first recorded state rather than `pending`.
    --
    -- There is deliberately no `identity_deleted` between `uploads_removed` and
    -- `done`: the identity is deleted BY the transition to `done`, in the same
    -- auth.sqlite transaction that records it. A stage recorded before the work
    -- it names would be a durable record that is false.
    stage            TEXT NOT NULL DEFAULT 'frozen'
        CHECK (stage IN (
            'frozen', 'projects_deleted', 'uploads_removed', 'done', 'failed'
        )),
    -- A terminal failure is an operational stop, not permission to recreate
    -- or reactivate a partly deleted identity. Keep the last safe stage so an
    -- explicit retry can resume without repeating completed destruction.
    resume_stage     TEXT
        CHECK (resume_stage IS NULL OR resume_stage IN (
            'frozen', 'projects_deleted', 'uploads_removed'
        )),
    attempts         INTEGER NOT NULL DEFAULT 0,
    next_attempt_at  TEXT,
    -- `blocked` means a workflow is still running on one of the captured
    -- projects. The operation PARKS: it stays disabled, touches nothing
    -- belonging to the busy project, and resumes when clear.
    error_category   TEXT
        CHECK (error_category IS NULL
               OR error_category IN ('retryable', 'terminal', 'blocked')),
    error_message    TEXT,
    -- Advancement claim, the same compare-and-set as the project ledger.
    claim_token      TEXT,
    boot_id          TEXT,
    claimed_at       TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    completed_at     TEXT
) STRICT;

-- One unfinished deletion per account. `failed` deliberately remains in the
-- index: the account may already have lost projects/uploads and must stay a
-- tombstone until the operation resumes and reaches `done`.
CREATE UNIQUE INDEX ux_auth_user_deletion_unfinished
    ON auth_user_deletion_operation (target_user_id)
    WHERE stage <> 'done';

CREATE INDEX ix_auth_user_deletion_pending
    ON auth_user_deletion_operation (stage, next_attempt_at);

-- The captured set: every project the account owned at freeze time, written
-- before any of them is touched.
--
-- `project_id` references NOTHING. It names rows in a different database that
-- this operation is in the middle of destroying; a foreign key here could not
-- be satisfied and would describe the wrong lifetime anyway.
CREATE TABLE auth_user_deletion_project (
    operation_id   TEXT NOT NULL
        REFERENCES auth_user_deletion_operation(id) ON DELETE CASCADE,
    project_id     TEXT NOT NULL,
    -- Its PERSISTED completion state. Finalization reads this rather than
    -- querying the control database, which would mean holding an auth.sqlite
    -- write transaction while taking a lock in another store — the lock-order
    -- hazard the freeze design also avoids.
    state          TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'deleted', 'failed')),
    -- The child `project_deletion_operation` this delegated to, so nested
    -- progress and failures are diagnosable from here. Again no FK: it lives
    -- in the control plane, a different database.
    project_deletion_operation_id TEXT,
    remainder      TEXT,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (operation_id, project_id)
) STRICT;
