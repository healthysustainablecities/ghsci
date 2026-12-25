-- migration-lint: destructive drop-constraint -- the application makes the same check
--     in the same transaction, and no data is touched. An older release needs no restore, only
--     to forget this file, or its runs refuse a migration they do not know (tested):
--     DELETE FROM ghsci._migration WHERE name = '0030_relationship_without_feature_fk.sql';
--
-- 0030: containment and proximity edges stop paying two per-row foreign keys
-- to `feature`, as indicator results did in 0014.
--
-- Every inserted edge took FOR KEY SHARE on its child and on its parent, one
-- lookup each through the partitioned `feature`. On London (1,066,600
-- sample-point edges, the apply's own INSERT ... unnest in 100,000-row
-- statements into a copy of the project's partition with its five indexes,
-- three rounds each) the insert took 74 to 129 s with the two keys and 14 to
-- 20 s without them.
--
-- What the keys guaranteed still holds without them:
--
-- * Both writers check, in the transaction that inserts, that every endpoint
--   exists and is current, with one set-based query
--   (`columnar_apply._validate_features_current`,
--   `_rows.validate_feature_ids_current`), and refuse the write otherwise.
--   The keys never checked currency.
-- * Features are never deleted row by row; a project's data goes as a whole.
-- * DuckDB has had no such key since its migration 0003.
--
-- The key to `projects` stays: it is one lookup per statement's project.

ALTER TABLE @curated@.feature_relationship
    DROP CONSTRAINT IF EXISTS feature_relationship_parent_feature_id_fkey,
    DROP CONSTRAINT IF EXISTS feature_relationship_child_feature_id_fkey;
