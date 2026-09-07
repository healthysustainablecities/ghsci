-- 0012 — pack the indexes full, because nothing updates them in place.
--
-- Two changes, both cheap now and expensive later: after 0011 every index on the
-- five partitioned tables is created on the parent and propagated to each
-- partition as it is made, so the storage parameters set here are inherited by
-- every partition a project will ever get.
--
-- 1. FILLFACTOR. The btree default is 90 — right for a table whose rows are
--    updated in place, wasteful for these, which are bulk-loaded once per apply
--    and then read. On the deployment before the rebuild, indexes were 2.4 GB of
--    a 3.15 GB database, so the tenth held back for updates that never come was
--    roughly 240 MB.
--
-- 2. NO PER-SRID INDEX SPLIT, and this is worth recording because both the
--    audit and the plan called for one. `feature.geometry` is untyped and
--    carries 4326 for every layer except `sample_point`, which lives in the
--    network's metric CRS, so one GiST tree spans degrees and metres — real,
--    and measured on the deployment (4326 with 32633 and 32755).
--
--    Splitting it into partial indexes per SRID DOES NOT WORK. A partial index
--    is only usable when the planner can prove the query implies its predicate,
--    and no spatial query mentions `ST_SRID(geometry)` — they filter on
--    `is_current` and a bbox overlap. With the split in place the tile
--    predicate stopped using any index at all and fell back to a sequential
--    scan; `test_the_dense_tile_intersect_reads_the_gist_index` caught it.
--    Making it work would mean adding an SRID predicate to every spatial read,
--    which is a far worse trade than the index quality it buys.
--
--    Partitioning already took most of that quality anyway: a partition holds
--    one project and therefore at most one metric CRS, so the mixing left in
--    any single tree is degrees against one metric system rather than three.
--
-- `ST_Subdivide` is deliberately absent. It is the standard advice for
-- polygon-heavy spatial schemas and it is wrong here: measured average 6
-- vertices per polygon, only 28 rows above 500. Recorded so the next reader does
-- not have to re-derive that it was considered.

-- ---- geometry: one homogeneous tree per coordinate system -----------------

DROP INDEX IF EXISTS @curated@.gix_feature_geometry;
CREATE INDEX gix_feature_geometry
    ON @curated@.feature USING gist (geometry) WITH (fillfactor = 100)
    WHERE is_current;

-- ---- btrees: packed full, because nothing updates them in place ----------

DROP INDEX IF EXISTS @curated@.ux_feature_current_identity;
CREATE UNIQUE INDEX ux_feature_current_identity
    ON @curated@.feature (project_id, feature_type_id, source_id, source_record_ref)
    WITH (fillfactor = 100) WHERE is_current;

DROP INDEX IF EXISTS @curated@.ix_feature_current_page;
CREATE INDEX ix_feature_current_page
    ON @curated@.feature (project_id, type_slug, created_at, id)
    WITH (fillfactor = 100) WHERE is_current;

DROP INDEX IF EXISTS @curated@.ix_feature_type_id;
CREATE INDEX ix_feature_type_id
    ON @curated@.feature (feature_type_id) WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ix_feature_source;
CREATE INDEX ix_feature_source
    ON @curated@.feature (source_id) WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ux_observation_current_identity;
CREATE UNIQUE INDEX ux_observation_current_identity
    ON @curated@.observation (project_id, feature_id, attribute_key)
    WITH (fillfactor = 100) WHERE is_current;

DROP INDEX IF EXISTS @curated@.ix_observation_feature;
CREATE INDEX ix_observation_feature
    ON @curated@.observation (feature_id) WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ix_observation_source;
CREATE INDEX ix_observation_source
    ON @curated@.observation (source_id) WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ix_observation_current_attribute;
CREATE INDEX ix_observation_current_attribute
    ON @curated@.observation (project_id, attribute_key)
    WITH (fillfactor = 100) WHERE is_current;

DROP INDEX IF EXISTS @curated@.ix_relationship_parent;
CREATE INDEX ix_relationship_parent
    ON @curated@.feature_relationship (parent_feature_id, relationship_kind)
    WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ix_relationship_child;
CREATE INDEX ix_relationship_child
    ON @curated@.feature_relationship (child_feature_id, relationship_kind)
    WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ix_indicator_result_feature;
CREATE INDEX ix_indicator_result_feature
    ON @curated@.indicator_result (feature_id) WITH (fillfactor = 100);

DROP INDEX IF EXISTS @curated@.ix_indicator_result_set;
CREATE INDEX ix_indicator_result_set
    ON @curated@.indicator_result (result_set_id, feature_id)
    WITH (fillfactor = 100);

-- The `project_id` indexes are NOT rebuilt with a fillfactor: since 0011 the
-- partition key is the partition, so `WHERE project_id = ?` is answered by
-- pruning and these exist only for the planner's benefit on the parent. They are
-- small and about to be smaller; rebuilding them buys nothing.
--
-- The unique partial indexes on `feature_relationship` keep the default: they
-- carry `NULLS NOT DISTINCT` predicates that make them the one place in this
-- schema where a row genuinely changes shape in flight (`valid_to` and
-- `is_current` are updated on retire), so leaving room on the page is correct
-- there and only there.
