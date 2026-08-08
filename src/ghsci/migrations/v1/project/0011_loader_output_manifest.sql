-- Durable per-loader output manifest: what one succeeded ingestion run
-- produced, in enough detail to rehydrate a LoaderRunResult on an exact
-- identity reuse WITHOUT re-running the loader's data path or rewriting
-- canonical rows.
--
-- Validation anchor: per produced feature type, the same
-- ``count | md5(sorted (id, ingestion_run_id))`` digest the indicator
-- reuse keys use — recomputed at reuse time, a mismatch (external drift,
-- partial reset) falls back to the full recompute path.

CREATE TABLE catalog.loader_output_manifest (
    ingestion_run_id        UUID      PRIMARY KEY,
    integration_role        TEXT      NOT NULL,
    produced_feature_types  JSON      NOT NULL DEFAULT '[]',
    feature_digests_json    JSON      NOT NULL DEFAULT '{}',
    feature_count           INTEGER   NOT NULL DEFAULT 0,
    observation_count       INTEGER   NOT NULL DEFAULT 0,
    relationship_count      INTEGER   NOT NULL DEFAULT 0,
    batch_details_json      JSON      NOT NULL DEFAULT '{}',
    standardized_asset_json JSON,
    raw_asset_json          JSON,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
