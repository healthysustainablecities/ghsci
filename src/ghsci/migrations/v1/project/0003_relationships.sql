-- Per-project DB schema — typed feature relationships + closure.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md
-- "curated.feature_relationship" + "curated.feature_relationship_closure".
--
-- Three v1 kinds: spatial_containment (transitive, closure maintained),
-- network_proximity, euclidean_proximity.
--
-- Per-kind partial-unique invariants (per the architecture's
-- "Rules per kind" table) are **enforced at the repository layer** —
-- DuckDB v1.5 doesn't support partial unique indexes. The
-- FeatureRelationshipRepository.bulk_upsert_current_relationships
-- method runs the read-modify-write inside the per-project
-- single-writer transaction. PostgreSQL gets the partial unique
-- indexes from day one.

-- parent_feature_id / child_feature_id reference curated.feature.id;
-- the SQL FK is omitted because DuckDB v1.x blocks UPDATE on a parent
-- row whose PK is referenced by a child FK (even when the updated
-- column is unrelated to the FK). The retire-then-insert RMW on
-- curated.feature would otherwise be unworkable once any
-- relationship references a feature row. Integrity is enforced by
-- FeatureRelationshipRepository.bulk_upsert_current_relationships
-- (the only legal write path) which only accepts FeatureIds the
-- caller is responsible for verifying — same pattern as
-- indicator_result.feature_id (see migration 0006).
CREATE TABLE IF NOT EXISTS curated.feature_relationship (
    id                            UUID     PRIMARY KEY,
    parent_feature_id             UUID     NOT NULL,
    child_feature_id              UUID     NOT NULL,
    relationship_kind             TEXT     NOT NULL,
    relationship_metric           TEXT,
    distance_m                    DOUBLE,
    -- ingestion_run_id forward reference (table in 0004).
    derived_from_ingestion_run_id UUID     NOT NULL,
    -- baseline = NULL; references catalog.scenario.id (table in 0005).
    scenario_id                   UUID,
    is_removal                    BOOLEAN  NOT NULL DEFAULT false,
    metadata_json                 JSON     NOT NULL DEFAULT '{}',
    valid_from                    TIMESTAMP NOT NULL,
    valid_to                      TIMESTAMP,
    is_current                    BOOLEAN  NOT NULL,
    created_at                    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (relationship_kind IN (
        'spatial_containment', 'network_proximity', 'euclidean_proximity'
    )),
    CHECK (
        relationship_metric IS NULL
        OR relationship_metric IN ('network_walking', 'network_cycling', 'euclidean')
    ),
    -- Containment kinds carry no metric / distance; proximity kinds carry both.
    CHECK (
        (relationship_kind = 'spatial_containment'
            AND relationship_metric IS NULL AND distance_m IS NULL)
        OR (relationship_kind <> 'spatial_containment'
            AND relationship_metric IS NOT NULL)
    ),
    -- is_removal only meaningful when scenario_id is set.
    CHECK (NOT is_removal OR scenario_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_relationship_parent
    ON curated.feature_relationship
    (parent_feature_id, relationship_kind, is_current);
CREATE INDEX IF NOT EXISTS ix_relationship_child
    ON curated.feature_relationship
    (child_feature_id, relationship_kind, is_current);
CREATE INDEX IF NOT EXISTS ix_relationship_kind_current
    ON curated.feature_relationship (relationship_kind, is_current, scenario_id);
-- Distance filter — required for list_proximate's index-supported reads.
CREATE INDEX IF NOT EXISTS ix_relationship_distance
    ON curated.feature_relationship
    (relationship_kind, relationship_metric, distance_m)
    -- WHERE clause omitted: DuckDB v1.5 lacks partial-index support.
    ;

-- ---- curated.feature_relationship_closure -------------------------
-- Pre-materialized transitive closure for containment-style kinds
-- (currently spatial_containment). Joe-Celko closure-table pattern.
-- Maintained by FeatureRelationshipRepository.bulk_upsert_current_-
-- relationships in the same transaction as the underlying base-row
-- write; application code never inserts directly.
-- ancestor_feature_id / descendant_feature_id reference
-- curated.feature.id; the SQL FK is omitted for the same DuckDB v1.x
-- UPDATE-on-FK-referenced-parent reason as feature_relationship
-- above. The closure table is only ever populated by
-- FeatureRelationshipRepository's closure-maintenance algorithm; no
-- other write path inserts here.
CREATE TABLE IF NOT EXISTS curated.feature_relationship_closure (
    id                       UUID     PRIMARY KEY,
    ancestor_feature_id      UUID     NOT NULL,
    descendant_feature_id    UUID     NOT NULL,
    relationship_kind        TEXT     NOT NULL,
    depth                    INTEGER  NOT NULL,
    path_json                JSON     NOT NULL,
    scenario_id              UUID,
    is_removal               BOOLEAN  NOT NULL DEFAULT false,
    valid_from               TIMESTAMP NOT NULL,
    valid_to                 TIMESTAMP,
    is_current               BOOLEAN  NOT NULL,
    created_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (relationship_kind IN ('spatial_containment')),
    CHECK (depth >= 1),
    CHECK (NOT is_removal OR scenario_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_closure_ancestor
    ON curated.feature_relationship_closure
    (ancestor_feature_id, relationship_kind, is_current);
CREATE INDEX IF NOT EXISTS ix_closure_descendant
    ON curated.feature_relationship_closure
    (descendant_feature_id, relationship_kind, is_current);
