-- Durable retry bounds for the two loops the reconciler drives.
--
-- Both counters must survive a restart: the reconciler runs every 2 seconds
-- and a process bounce resets any in-memory count, which is exactly how a
-- persistent failure becomes an invisible forever-loop instead of a terminal,
-- user-visible one.
--
--   publication_attempts — reconcile() retries of a marker_committed
--     publication whose control-plane commit keeps failing.
--   relaunch_attempts — relaunches of a durably-ready phase that has no
--     living executor.

ALTER TABLE phase_runs ADD COLUMN publication_attempts INTEGER NOT NULL DEFAULT 0;

ALTER TABLE phase_runs ADD COLUMN relaunch_attempts INTEGER NOT NULL DEFAULT 0;
