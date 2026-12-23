-- The hidden project a saved snapshot is run again in (ADR 0033).
--
-- Both columns are set on such a project and on no other: the project whose snapshot
-- it is, and the snapshot. Lists of projects leave it out, and it is deleted once its
-- results are stored with the snapshot. NOT foreign keys: a snapshot is a file, and
-- the project it is of may be deleted while this one still runs.
ALTER TABLE projects ADD COLUMN rerun_of_project_id TEXT;
ALTER TABLE projects ADD COLUMN rerun_of_snapshot_id TEXT;
