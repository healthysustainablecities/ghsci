-- Measured per-account disk footprint, cached.
--
-- DERIVED and OPERATIONAL, and about FILES, so it lands here rather than in the
-- identity series (the placement rule stated in 0005_project_isolation.sql): a
-- factory reset deletes the uploads, project databases and artifacts these
-- numbers count, so the numbers must go with them. In auth.sqlite the cache
-- would survive the reset and report a confident, wrong figure carrying a
-- plausible timestamp -- which is worse than reporting nothing.
--
-- The ONLINE reset does not drop this file, though: control_db's online action
-- is "none" and routes/system.py purges control-plane tables one by one, by
-- hand. So an explicit `user_usage.purge_all()` sits beside the isolation purge
-- there. Without it the console would render "4.2 GB, measured 14:32" for
-- accounts whose data was deleted seconds earlier.
--
-- FROZEN FROM MERGE. Once applied on any box, editing this file raises
-- MigrationChecksumMismatch at startup and the API refuses to boot -- including
-- after a revert makes it look unreleased again. Corrections are 0008.
--
-- Nothing here is a quota. There is no limit column, no ceiling and no
-- enforcement path: the console displays what an account is holding, and every
-- decision about it is a human one.
--
-- Conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits, and no triggers (the statement
-- splitter cannot parse a CREATE TRIGGER body).

CREATE TABLE user_storage_usage (
    -- The auth user id. NOT a foreign key: the identity it names lives in a
    -- different database file. Rows for accounts that no longer exist are
    -- harmless -- the console's list is driven by auth.sqlite, so an orphan is
    -- never read, and each sweep replaces the whole table.
    user_id            TEXT NOT NULL PRIMARY KEY,
    total_bytes        INTEGER NOT NULL CHECK (total_bytes        >= 0),
    uploads_bytes      INTEGER NOT NULL CHECK (uploads_bytes      >= 0),
    project_data_bytes INTEGER NOT NULL CHECK (project_data_bytes >= 0),
    artifacts_bytes    INTEGER NOT NULL CHECK (artifacts_bytes    >= 0),
    -- When the walk that produced these numbers ran. Rendered beside every
    -- figure: a byte count with no timestamp invites an administrator to read a
    -- month-old measurement as current.
    measured_at        TEXT NOT NULL
) STRICT;

-- No index. The PRIMARY KEY is the only access path: the table is read whole
-- and written whole.
