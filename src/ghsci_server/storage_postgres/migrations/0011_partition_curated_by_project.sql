-- 0011 — partition the curated fact tables by project.
--
-- WHY. Deleting one project's features took 78.5 s in a single statement on the
-- deployment, and the plan was already optimal (index scan on ix_feature_project):
-- a row store simply has to visit every row, check every foreign key and
-- maintain 14 indexes. Under LIST partitioning the same operation is a
-- catalog update — DETACH and DROP — and every index is scoped to one city
-- instead of the whole estate, which is what stops index size growing with the
-- number of projects (indexes are already 2.4 GB of a 3.15 GB database).
--
-- THE CONSTRAINT THAT SHAPES ALL OF THIS. PostgreSQL requires the partition key
-- in every unique constraint, and none of these tables qualified: all four
-- primary keys were a bare `(id)`. So every primary key becomes
-- `(project_id, id)`, the two relationship uniques and the observation identity
-- unique gain a leading `project_id`, and — because a bare `UNIQUE (id)` is not
-- permitted on a partitioned table — every foreign key pointing at `feature`
-- or `observation` becomes composite. That is semantically free: `feature_id`
-- already implies its project. It is not textually free, which is why this
-- migration is long.
--
-- `ux_feature_current_identity` already led with `project_id` and is unchanged.
--
-- WHY A DEFAULT PARTITION EXISTS AND WHY IT MUST STAY EMPTY. Rows for a project
-- with no partition of its own would otherwise be rejected outright. But a
-- DEFAULT partition is a trap: once rows for project X land in it, creating X's
-- own partition fails, because PostgreSQL must prove no DEFAULT row belongs in
-- the new one and that check scans and then errors. So DEFAULT is a safety net
-- for correctness, never the normal path — `PostgresBackend` creates each
-- project's partitions when the project is created, and this migration creates
-- them for every project that already exists.
--
-- `indicator_result_set` is deliberately NOT partitioned: 45 rows, and it is the
-- parent of `indicator_result`, which stays a perfectly ordinary foreign key.

-- ---- 1. feature ----------------------------------------------------------

ALTER TABLE @curated@.feature RENAME TO feature_unpartitioned;

-- `LIKE` rather than retyping the columns: the shape must track 0002 exactly,
-- and a hand-copied column list is a future divergence waiting to happen.
-- INCLUDING INDEXES is deliberately absent — the primary key it would copy is
-- the bare `(id)` this migration exists to replace.
CREATE TABLE @curated@.feature (
    LIKE @curated@.feature_unpartitioned INCLUDING DEFAULTS INCLUDING CONSTRAINTS
) PARTITION BY LIST (project_id);

CREATE TABLE @curated@.feature_unassigned PARTITION OF @curated@.feature DEFAULT;

-- ---- 2. observation ------------------------------------------------------

ALTER TABLE @curated@.observation RENAME TO observation_unpartitioned;

CREATE TABLE @curated@.observation (
    LIKE @curated@.observation_unpartitioned INCLUDING DEFAULTS INCLUDING CONSTRAINTS
) PARTITION BY LIST (project_id);

CREATE TABLE @curated@.observation_unassigned
    PARTITION OF @curated@.observation DEFAULT;

-- ---- 3. observation_lineage (0010's satellite) ---------------------------

ALTER TABLE @curated@.observation_lineage RENAME TO observation_lineage_unpartitioned;

CREATE TABLE @curated@.observation_lineage (
    LIKE @curated@.observation_lineage_unpartitioned
        INCLUDING DEFAULTS INCLUDING CONSTRAINTS
) PARTITION BY LIST (project_id);

CREATE TABLE @curated@.observation_lineage_unassigned
    PARTITION OF @curated@.observation_lineage DEFAULT;

-- ---- 4. feature_relationship ---------------------------------------------

ALTER TABLE @curated@.feature_relationship RENAME TO feature_relationship_unpartitioned;

CREATE TABLE @curated@.feature_relationship (
    LIKE @curated@.feature_relationship_unpartitioned
        INCLUDING DEFAULTS INCLUDING CONSTRAINTS
) PARTITION BY LIST (project_id);

CREATE TABLE @curated@.feature_relationship_unassigned
    PARTITION OF @curated@.feature_relationship DEFAULT;

-- ---- 5. indicator_result -------------------------------------------------

ALTER TABLE @curated@.indicator_result RENAME TO indicator_result_unpartitioned;

CREATE TABLE @curated@.indicator_result (
    LIKE @curated@.indicator_result_unpartitioned
        INCLUDING DEFAULTS INCLUDING CONSTRAINTS
) PARTITION BY LIST (project_id);

CREATE TABLE @curated@.indicator_result_unassigned
    PARTITION OF @curated@.indicator_result DEFAULT;

-- ---- 6. a partition set per existing project -----------------------------
--
-- Created BEFORE the copy, so no row ever passes through the default partition.
-- The name carries the project's id with dashes stripped: a partition name is
-- an identifier, and `project_<uuid>` with dashes would need quoting everywhere.

DO $$
DECLARE
    project RECORD;
    suffix  TEXT;
BEGIN
    FOR project IN SELECT id FROM @global@.projects LOOP
        suffix := replace(project.id::text, '-', '');
        EXECUTE format(
            'CREATE TABLE @curated@.feature_p%s PARTITION OF @curated@.feature '
            'FOR VALUES IN (%L)', suffix, project.id);
        EXECUTE format(
            'CREATE TABLE @curated@.observation_p%s PARTITION OF @curated@.observation '
            'FOR VALUES IN (%L)', suffix, project.id);
        EXECUTE format(
            'CREATE TABLE @curated@.observation_lineage_p%s '
            'PARTITION OF @curated@.observation_lineage '
            'FOR VALUES IN (%L)', suffix, project.id);
        EXECUTE format(
            'CREATE TABLE @curated@.feature_relationship_p%s '
            'PARTITION OF @curated@.feature_relationship '
            'FOR VALUES IN (%L)', suffix, project.id);
        EXECUTE format(
            'CREATE TABLE @curated@.indicator_result_p%s '
            'PARTITION OF @curated@.indicator_result '
            'FOR VALUES IN (%L)', suffix, project.id);
    END LOOP;
END $$;

-- ---- 7. copy, parents before children ------------------------------------

INSERT INTO @curated@.feature SELECT * FROM @curated@.feature_unpartitioned;
INSERT INTO @curated@.observation SELECT * FROM @curated@.observation_unpartitioned;
INSERT INTO @curated@.observation_lineage
    SELECT * FROM @curated@.observation_lineage_unpartitioned;
INSERT INTO @curated@.feature_relationship
    SELECT * FROM @curated@.feature_relationship_unpartitioned;
INSERT INTO @curated@.indicator_result
    SELECT * FROM @curated@.indicator_result_unpartitioned;

-- ---- 8. drop the originals ------------------------------------------------
--
-- CASCADE because the old tables still own the foreign keys pointing INTO them
-- from the other originals; those references are rebuilt against the partitioned
-- tables in step 10.

DROP TABLE @curated@.indicator_result_unpartitioned CASCADE;
DROP TABLE @curated@.feature_relationship_unpartitioned CASCADE;
DROP TABLE @curated@.observation_lineage_unpartitioned CASCADE;
DROP TABLE @curated@.observation_unpartitioned CASCADE;
DROP TABLE @curated@.feature_unpartitioned CASCADE;

-- ---- 9. keys and indexes --------------------------------------------------
--
-- Every unique carries `project_id` first; that is the partitioning rule, not a
-- preference. Indexes created on a partitioned parent propagate to every
-- partition, existing and future.

ALTER TABLE @curated@.feature
    ADD CONSTRAINT feature_pkey PRIMARY KEY (project_id, id);
ALTER TABLE @curated@.observation
    ADD CONSTRAINT observation_pkey PRIMARY KEY (project_id, id);
ALTER TABLE @curated@.observation_lineage
    ADD CONSTRAINT observation_lineage_pkey PRIMARY KEY (project_id, observation_id);
ALTER TABLE @curated@.feature_relationship
    ADD CONSTRAINT feature_relationship_pkey PRIMARY KEY (project_id, id);
ALTER TABLE @curated@.indicator_result
    ADD CONSTRAINT indicator_result_pkey PRIMARY KEY (project_id, id);

CREATE UNIQUE INDEX ux_feature_current_identity
    ON @curated@.feature (project_id, feature_type_id, source_id, source_record_ref)
    WHERE is_current;
CREATE INDEX ix_feature_project ON @curated@.feature (project_id);
CREATE INDEX ix_feature_type_id ON @curated@.feature (feature_type_id);
CREATE INDEX ix_feature_source ON @curated@.feature (source_id);
CREATE INDEX ix_feature_current_page
    ON @curated@.feature (project_id, type_slug, created_at, id) WHERE is_current;
CREATE INDEX gix_feature_geometry
    ON @curated@.feature USING gist (geometry) WHERE is_current;

CREATE UNIQUE INDEX ux_observation_current_identity
    ON @curated@.observation (project_id, feature_id, attribute_key) WHERE is_current;
CREATE INDEX ix_observation_project ON @curated@.observation (project_id);
CREATE INDEX ix_observation_feature ON @curated@.observation (feature_id);
CREATE INDEX ix_observation_source ON @curated@.observation (source_id);
CREATE INDEX ix_observation_current_attribute
    ON @curated@.observation (project_id, attribute_key) WHERE is_current;

CREATE INDEX ix_observation_lineage_project
    ON @curated@.observation_lineage (project_id);

CREATE UNIQUE INDEX ux_relationship_current_containment
    ON @curated@.feature_relationship
       (project_id, child_feature_id, relationship_kind, scenario_id)
    NULLS NOT DISTINCT
    WHERE is_current AND relationship_kind = 'spatial_containment';
CREATE UNIQUE INDEX ux_relationship_current_proximity
    ON @curated@.feature_relationship
       (project_id, parent_feature_id, child_feature_id, relationship_kind,
        relationship_metric, scenario_id)
    NULLS NOT DISTINCT
    WHERE is_current AND relationship_kind <> 'spatial_containment';
CREATE INDEX ix_relationship_project ON @curated@.feature_relationship (project_id);
CREATE INDEX ix_relationship_parent
    ON @curated@.feature_relationship (parent_feature_id, relationship_kind);
CREATE INDEX ix_relationship_child
    ON @curated@.feature_relationship (child_feature_id, relationship_kind);
-- `ix_relationship_scenario` and `ix_relationship_ingestion_run` are NOT
-- recreated: 0 scans each on the deployment, 29 MB between them, and every
-- index costs on the write path this schema is dominated by.

CREATE INDEX ix_indicator_result_project ON @curated@.indicator_result (project_id);
CREATE INDEX ix_indicator_result_feature ON @curated@.indicator_result (feature_id);
CREATE INDEX ix_indicator_result_set
    ON @curated@.indicator_result (result_set_id, feature_id);

-- ---- 10. foreign keys, now composite --------------------------------------

ALTER TABLE @curated@.feature
    ADD CONSTRAINT feature_project_id_fkey
        FOREIGN KEY (project_id) REFERENCES @global@.projects(id),
    ADD CONSTRAINT feature_feature_type_id_fkey
        FOREIGN KEY (feature_type_id) REFERENCES @curated@.feature_type(id),
    ADD CONSTRAINT feature_source_id_fkey
        FOREIGN KEY (source_id) REFERENCES @catalog@.data_source(id);

ALTER TABLE @curated@.observation
    ADD CONSTRAINT observation_project_id_fkey
        FOREIGN KEY (project_id) REFERENCES @global@.projects(id),
    ADD CONSTRAINT observation_feature_id_fkey
        FOREIGN KEY (project_id, feature_id)
        REFERENCES @curated@.feature (project_id, id),
    ADD CONSTRAINT observation_source_id_fkey
        FOREIGN KEY (source_id) REFERENCES @catalog@.data_source(id);

ALTER TABLE @curated@.observation_lineage
    ADD CONSTRAINT observation_lineage_observation_id_fkey
        FOREIGN KEY (project_id, observation_id)
        REFERENCES @curated@.observation (project_id, id) ON DELETE CASCADE;

ALTER TABLE @curated@.feature_relationship
    ADD CONSTRAINT feature_relationship_project_id_fkey
        FOREIGN KEY (project_id) REFERENCES @global@.projects(id),
    ADD CONSTRAINT feature_relationship_parent_feature_id_fkey
        FOREIGN KEY (project_id, parent_feature_id)
        REFERENCES @curated@.feature (project_id, id),
    ADD CONSTRAINT feature_relationship_child_feature_id_fkey
        FOREIGN KEY (project_id, child_feature_id)
        REFERENCES @curated@.feature (project_id, id);

ALTER TABLE @curated@.indicator_result
    ADD CONSTRAINT indicator_result_project_id_fkey
        FOREIGN KEY (project_id) REFERENCES @global@.projects(id),
    ADD CONSTRAINT indicator_result_feature_id_fkey
        FOREIGN KEY (project_id, feature_id)
        REFERENCES @curated@.feature (project_id, id),
    ADD CONSTRAINT indicator_result_result_set_id_fkey
        FOREIGN KEY (result_set_id)
        REFERENCES @curated@.indicator_result_set(id);

-- ---- 11. row-level security -----------------------------------------------
--
-- Policies live on the partitioned parent and are enforced for access through
-- it, which is how every repository reads. Recreated here because the tables
-- these replace carried them from 0006 and 0010.

ALTER TABLE @curated@.feature ENABLE ROW LEVEL SECURITY;
ALTER TABLE @curated@.observation ENABLE ROW LEVEL SECURITY;
ALTER TABLE @curated@.observation_lineage ENABLE ROW LEVEL SECURITY;
ALTER TABLE @curated@.feature_relationship ENABLE ROW LEVEL SECURITY;
ALTER TABLE @curated@.indicator_result ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant ON @curated@.feature FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY tenant ON @curated@.observation FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY tenant ON @curated@.observation_lineage FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY tenant ON @curated@.feature_relationship FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));
CREATE POLICY tenant ON @curated@.indicator_result FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));

-- Grants follow the same rule 0006 set for the runtime role: row DML only.
GRANT SELECT, INSERT, UPDATE, DELETE ON
    @curated@.feature, @curated@.observation, @curated@.observation_lineage,
    @curated@.feature_relationship, @curated@.indicator_result
    TO ghsci_app;

-- ---- 12. serving views ----------------------------------------------------
--
-- The CASCADE in step 8 took these with the tables they read: `feature_v`,
-- `observation_current_v` and `indicator_result_current_v` select from the
-- partitioned tables directly, and `indicator_result_compare_v` builds on the
-- last of those. Recreated verbatim from 0002 — their definitions do not change
-- here, only the tables underneath them do, which is the point of a view.

CREATE OR REPLACE VIEW @serving@.feature_v AS
SELECT
    id              AS feature_id,
    project_id,
    type_slug,
    geometry,
    attributes_json
FROM @curated@.feature
WHERE is_current = true;

CREATE OR REPLACE VIEW @serving@.observation_current_v AS
SELECT
    o.id                AS observation_id,
    o.project_id,
    o.feature_id,
    o.attribute_key,
    o.value_type,
    o.value_numeric,
    o.value_text,
    o.value_json,
    o.unit,
    o.quality_flag,
    o.confidence,
    o.valid_from,
    o.valid_to,
    o.created_at
FROM @curated@.observation o
WHERE o.is_current = true;

CREATE OR REPLACE VIEW @serving@.indicator_result_current_v AS
SELECT
    r.feature_id,
    rs.project_id,
    rs.indicator_slug,
    rs.id            AS result_set_id,
    rs.scenario_id,
    rs.network_mode,
    r.value_numeric,
    r.value_text,
    r.value_json,
    r.unit,
    r.quality_flag,
    r.computed_at
FROM @curated@.indicator_result r
JOIN @serving@.indicator_result_set_v rs ON rs.id = r.result_set_id
WHERE r.status = 'ok';

CREATE OR REPLACE VIEW @serving@.indicator_result_compare_v AS
SELECT
    base.feature_id,
    base.project_id,
    base.indicator_slug,
    scen.scenario_id,
    scen.network_mode,
    base.value_numeric    AS baseline_value_numeric,
    scen.value_numeric    AS scenario_value_numeric,
    base.value_json       AS baseline_value_json,
    scen.value_json       AS scenario_value_json,
    (scen.value_numeric - base.value_numeric) AS delta_numeric
FROM @serving@.indicator_result_current_v base
JOIN @serving@.indicator_result_current_v scen
    ON  scen.feature_id     = base.feature_id
    AND scen.indicator_slug = base.indicator_slug
    AND scen.network_mode   = base.network_mode
    AND scen.scenario_id IS NOT NULL
WHERE base.scenario_id IS NULL;

-- The four views above are recreated from 0002's text, which predates 0006 —
-- so they come back WITHOUT the `security_invoker` that 0006 set on them, and a
-- view that runs as its owner bypasses the row-level policies entirely. That is
-- a silent privilege escalation, caught by
-- `test_every_serving_view_runs_as_the_querying_role`. Restore it here rather
-- than trusting the reader of a future migration to remember 0006 exists.
ALTER VIEW @serving@.feature_v SET (security_invoker = true);
ALTER VIEW @serving@.observation_current_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_result_current_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_result_compare_v SET (security_invoker = true);
