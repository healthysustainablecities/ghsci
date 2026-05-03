-- Per-project DB schema — scenarios + scenario deltas (active in v1).
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md "catalog.scenario"
-- and "curated.scenario_delta", and 14_SCENARIO_ARCHITECTURE.md.
--
-- Scenario chain depth ≤ 5 + cycle prevention enforced at the
-- repository layer (resolve_ancestor_chain).

CREATE TABLE IF NOT EXISTS catalog.scenario (
    id                       UUID     PRIMARY KEY,
    -- project_id references the global projects.id; cross-DB
    -- application-level reference.
    project_id               UUID     NOT NULL,
    name                     TEXT     NOT NULL,
    description              TEXT,
    parent_scenario_id       UUID     REFERENCES catalog.scenario(id),
    -- config_snapshot_id references project_config_snapshot.id in the
    -- global DB; cross-DB application-level reference.
    config_snapshot_id       UUID     NOT NULL,
    created_by               TEXT,
    created_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Scenario name is project-unique.
CREATE UNIQUE INDEX IF NOT EXISTS ux_scenario_project_name
    ON catalog.scenario (project_id, name);

CREATE INDEX IF NOT EXISTS ix_scenario_parent
    ON catalog.scenario (parent_scenario_id);

-- ---- curated.scenario_delta ---------------------------------------
-- Append-only typed deltas per scenario. Six delta kinds.
CREATE TABLE IF NOT EXISTS curated.scenario_delta (
    id                              UUID     PRIMARY KEY,
    -- scenario_id references catalog.scenario(id) — application-level
    -- (DuckDB doesn't support cross-schema FKs).
    scenario_id                     UUID     NOT NULL,
    delta_kind                      TEXT     NOT NULL,
    target_feature_type_slug        TEXT,
    target_feature_id               UUID,
    target_attribute_key            TEXT,
    payload_json                    JSON     NOT NULL DEFAULT '{}',
    -- derived_from_ingestion_run_id references catalog.ingestion_run.id;
    -- application-level reference (DuckDB has no cross-schema FK support).
    derived_from_ingestion_run_id   UUID,
    created_at                      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (delta_kind IN (
        'feature_add', 'feature_remove',
        'observation_override', 'observation_remove',
        'relationship_add', 'relationship_remove'
    )),
    -- target_feature_id required for feature_remove / observation_*.
    CHECK (
        delta_kind NOT IN ('feature_remove', 'observation_override', 'observation_remove')
        OR target_feature_id IS NOT NULL
    ),
    -- target_attribute_key required for observation_*.
    CHECK (
        delta_kind NOT IN ('observation_override', 'observation_remove')
        OR target_attribute_key IS NOT NULL
    ),
    -- target_feature_type_slug required for feature_add.
    CHECK (
        delta_kind <> 'feature_add'
        OR target_feature_type_slug IS NOT NULL
    )
);

CREATE INDEX IF NOT EXISTS ix_delta_scenario_kind
    ON curated.scenario_delta (scenario_id, delta_kind);
CREATE INDEX IF NOT EXISTS ix_delta_target_feature
    ON curated.scenario_delta (target_feature_id);
