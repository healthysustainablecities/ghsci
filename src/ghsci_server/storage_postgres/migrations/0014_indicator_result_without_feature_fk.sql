-- 0014: indicator results stop paying a per-row foreign key to `feature`, and
-- two indexes nothing reads.
--
-- Every result row took FOR KEY SHARE on its feature, so writing one London
-- grid indicator dirtied and WAL-logged up to 19,600 `feature` pages, and after
-- a run every grid cell carried the xid of the last indicator that referenced
-- it. On London (160,824-row grid set, INSERT ... unnest, rolled back, three
-- rounds each) the write took 3.14 s with the key and the four indexes, 2.21 s
-- without the key, and 1.81 s also without the two indexes below. Dropping the
-- primary key as well bought nothing (1.92 s), so it stays.
--
-- What the key guaranteed still holds without it:
--
-- * Both repository writers (`_write_chunk`, `_write_batch`) check, in the
--   transaction that inserts, that every referenced feature exists, with one
--   set-based query, and refuse the write with `NotFoundError` otherwise.
-- * Features are never deleted row by row. They are retired
--   (`is_current = false`), which a key never checked anyway. A project's data
--   goes as a whole: its partitions are dropped results-first, so no result
--   can outlive its feature.
-- * The DuckDB-to-PostgreSQL migration copies whole tables, features before
--   results, and verifies the copy by digest.
--
-- The indexes: `(feature_id)` had 0 scans on London and existed to serve this
-- key's checks on feature deletes, which no longer happen. `(project_id)` holds
-- one constant value inside each project's partition. Reads go through
-- `(result_set_id, feature_id)`, which stays. Both are partitioned indexes, so
-- dropping them here drops every project's copy.

ALTER TABLE @curated@.indicator_result
    DROP CONSTRAINT IF EXISTS indicator_result_feature_id_fkey;

DROP INDEX IF EXISTS @curated@.ix_indicator_result_feature;
DROP INDEX IF EXISTS @curated@.ix_indicator_result_project;
