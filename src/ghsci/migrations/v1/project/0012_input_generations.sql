-- Constant-time indicator input identity.
--
-- Row-level lineage digests scale with city cardinality and were being rebuilt
-- for every grouped indicator. These generation tokens are bumped by the legal
-- canonical write paths in the same transaction as their data mutation.

CREATE TABLE catalog.input_generation (
    domain       TEXT      NOT NULL,
    scope_key    TEXT      NOT NULL,
    generation   UUID      NOT NULL,
    changed_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (domain, scope_key),
    CHECK (domain IN ('feature', 'observation', 'relationship', 'scenario'))
);

-- Backfill existing databases. Scope keys for multi-part identities are compact
-- JSON arrays, matching input_generation.scope_key() in the adapter.
INSERT INTO catalog.input_generation (domain, scope_key, generation)
SELECT 'feature', type_slug, uuid()
FROM curated.feature
WHERE is_current = TRUE
GROUP BY type_slug;

INSERT INTO catalog.input_generation (domain, scope_key, generation)
SELECT 'observation', to_json(list_value(f.type_slug, o.attribute_key)), uuid()
FROM curated.observation o
JOIN curated.feature f ON f.id = o.feature_id
WHERE o.is_current = TRUE AND f.is_current = TRUE
GROUP BY f.type_slug, o.attribute_key;

INSERT INTO catalog.input_generation (domain, scope_key, generation)
SELECT 'relationship',
       to_json(list_value(cf.type_slug, r.relationship_kind)), uuid()
FROM curated.feature_relationship r
JOIN curated.feature cf ON cf.id = r.child_feature_id
WHERE r.is_current = TRUE AND r.scenario_id IS NULL
GROUP BY cf.type_slug, r.relationship_kind;

INSERT INTO catalog.input_generation (domain, scope_key, generation)
SELECT 'scenario', id::VARCHAR, uuid()
FROM catalog.scenario;
