-- A terminal failure is an operational stop, not the end of account deletion.
-- The account may already have lost projects/uploads, so only `done` releases
-- the credential and uniqueness tombstone.

ALTER TABLE auth_user_deletion_operation
    ADD COLUMN resume_stage TEXT
        CHECK (resume_stage IS NULL OR resume_stage IN (
            'frozen', 'projects_deleted', 'uploads_removed'
        ));

-- Build the stronger index before removing the old one. If a database somehow
-- contains a failed operation plus a rival live operation for one user, this
-- statement fails closed instead of silently choosing which destructive
-- operation owns the account.
CREATE UNIQUE INDEX ux_auth_user_deletion_unfinished
    ON auth_user_deletion_operation (target_user_id)
    WHERE stage <> 'done';

DROP INDEX ux_auth_user_deletion_active;
