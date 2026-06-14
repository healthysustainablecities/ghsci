-- Per-project DB schema — typed feature relationships.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md "curated.feature_relationship".
--
-- Three v1 kinds: spatial_containment (transitive — descendants/ancestors
-- recomputed on read), network_proximity, euclidean_proximity.
--
-- There is no materialized transitive-closure table: it had zero production
-- readers and its parallel memory/duckdb maintenance was the riskiest code in
-- the storage layer. Transitive descendants/ancestors are recomputed on read
-- (recursive CTE in the duckdb adapter / shared BFS in memory + scenarios) —
-- containment hierarchies are depth <= 2 at single-city scale, so a read-time
-- walk is sub-millisecond. See docs/ARCH_REMEDIATION_PLAN_2026-06-14.md P1-03'.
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
    id                            UUID     NOT NULL,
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

-- NOTE: no ART secondary indexes on this retire-then-insert table. DuckDB 1.5.2
-- fatal-aborts during ART index maintenance when current rows are retired on
-- re-apply (same reason as curated.feature/observation). Relationship reads use
-- filtered columnar scans at single-city scale.
