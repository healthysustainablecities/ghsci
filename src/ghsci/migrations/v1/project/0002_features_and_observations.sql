-- Per-project DB schema — features + observations + file assets.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md.
--
-- Current-row uniqueness on feature and observation is **enforced at
-- the repository layer** because DuckDB v1.5 does not support partial
-- unique indexes (verified: see 02_DATABASE_ARCHITECTURE.md "DuckDB
-- requirements"). The bulk_insert_features /
-- bulk_upsert_current_observations methods do read-modify-write
-- inside the per-project single-writer transaction.

-- ---- curated.feature ----------------------------------------------
-- Geometries are EPSG:4326 unless explicitly otherwise (canonical
-- CRS invariant; loaders reproject in the standardize step).
CREATE TABLE IF NOT EXISTS curated.feature (
    id                   UUID     NOT NULL,
    feature_type_id      UUID     NOT NULL REFERENCES curated.feature_type(id),
    type_slug            TEXT     NOT NULL,
    -- source_id references catalog.data_source(id); DuckDB does not
    -- support cross-schema FKs, so this is an application-level
    -- reference enforced by the FeatureRepository on insert.
    source_id            UUID     NOT NULL,
    -- ingestion_run_id references catalog.ingestion_run.id (created in 0004);
    -- not enforced as a DB FK because feature inserts and ingestion_run
    -- writes share a transaction, and the FK is a forward reference at
    -- this migration step.
    ingestion_run_id     UUID     NOT NULL,
    geometry             GEOMETRY NOT NULL,
    name                 TEXT,
    source_record_ref    TEXT     NOT NULL,
    attributes_json      JSON     NOT NULL DEFAULT '{}',
    valid_from           TIMESTAMP NOT NULL,
    valid_to             TIMESTAMP,
    is_current           BOOLEAN  NOT NULL,
    created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- R-tree spatial index over the active geometry (spatial extension ≥ 1.1).
CREATE INDEX IF NOT EXISTS rt_feature_geometry
    ON curated.feature USING RTREE (geometry);

-- NOTE: curated.feature deliberately has NO ART secondary indexes — only the
-- RTREE above (for map bbox reads). DuckDB 1.5.2 fatal-aborts the process during
-- ART index maintenance when a re-apply retires current rows (UPDATE
-- valid_to/is_current) and inserts replacements ("Failed to delete all rows from
-- index" / "Failed to append to PRIMARY_*"). A DuckDB upgrade is unavailable
-- (pyproject pins !=1.5.3 for a spatial-checkpoint regression). Feature reads
-- (list_current_features by type / source_record_ref) are filtered columnar
-- scans, fast at single-city scale. Reintroducing an ART index here regresses
-- re-apply — see tests/contract/duckdb/test_schema_invariants.py.

-- ---- curated.observation ------------------------------------------
-- Long-format measured/derived values. Exactly one of
-- value_numeric / value_text / value_json is populated unless
-- quality_flag = 'null' (canonical no-value encoding).
-- feature_id references curated.feature(id); the SQL FK is omitted
-- because DuckDB v1.x blocks UPDATE on a parent row whose PK is
-- referenced by a child FK (even when the updated column is
-- unrelated to the FK). The retire-then-insert RMW on
-- curated.feature would otherwise be unworkable once any observation
-- references a feature row. Integrity is enforced by
-- ObservationRepository.bulk_upsert_current_observations validating
-- every feature_id against curated.feature inside the same atomic()
-- block — same pattern as feature_relationship.{parent,child}_-
-- feature_id (migration 0003) and indicator_result.feature_id
-- (migration 0006).
CREATE TABLE IF NOT EXISTS curated.observation (
    id                  UUID     NOT NULL,
    feature_id          UUID     NOT NULL,
    -- source_id references catalog.data_source(id) — application-level
    -- (DuckDB has no cross-schema FK support).
    source_id           UUID     NOT NULL,
    -- ingestion_run_id forward reference (table in 0004).
    ingestion_run_id    UUID     NOT NULL,
    attribute_key       TEXT     NOT NULL,
    value_type          TEXT     NOT NULL,
    value_numeric       DOUBLE,
    value_text          TEXT,
    value_json          JSON,
    unit                TEXT,
    quality_flag        TEXT     NOT NULL DEFAULT 'ok',
    confidence          DOUBLE,
    lineage_json        JSON     NOT NULL DEFAULT '{}',
    valid_from          TIMESTAMP NOT NULL,
    valid_to            TIMESTAMP,
    is_current          BOOLEAN  NOT NULL,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (value_type IN (
        'numeric', 'integer', 'boolean', 'text', 'categorical', 'object', 'array'
    )),
    CHECK (quality_flag IN (
        'null', 'ok', 'low_coverage', 'imputed', 'interpolated', 'suspect'
    )),
    -- Value-column-union invariant (per 06_CANONICAL_DATA_MODEL.md):
    -- exactly one of value_numeric / value_text / value_json populated
    -- unless quality_flag = 'null' (canonical no-value).
    CHECK (
        quality_flag = 'null'
        OR (
            (CASE WHEN value_numeric IS NOT NULL THEN 1 ELSE 0 END)
          + (CASE WHEN value_text    IS NOT NULL THEN 1 ELSE 0 END)
          + (CASE WHEN value_json    IS NOT NULL THEN 1 ELSE 0 END) = 1
        )
    ),
    CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0))
);

-- NOTE: curated.observation carries NO secondary indexes (and no PRIMARY KEY —
-- see the id column). DuckDB 1.5.2's ART index maintenance FATAL-aborts the
-- process during the retire-then-reinsert churn of a re-apply ("Failed to append
-- to PRIMARY_observation_0" on insert; "Failed to delete all rows from index.
-- Only deleted 0 out of 1 rows" on the retire-UPDATE — the latter fires even
-- retiring a single row, so it's an index-maintenance bug, not scale). A DuckDB
-- upgrade is not available (pyproject pins !=1.5.3; 1.5.2 is the ceiling). The
-- observation read paths (list_current_observations / list_current_values, keyed
-- by attribute_key (+ feature_type join)) are filtered columnar scans that are
-- fast at single-city scale without these indexes; the safety is the price of a
-- re-apply that doesn't crash. Reintroducing an index here regresses re-apply —
-- see tests/contract/duckdb/test_schema_invariants.py.

-- ---- catalog.file_asset -------------------------------------------
-- Registers durable files (Raw, Standardized, materialization, report
-- output). Files are assets, not canonical results.
CREATE TABLE IF NOT EXISTS catalog.file_asset (
    id                  UUID     PRIMARY KEY,
    source_id           UUID     REFERENCES catalog.data_source(id),
    -- ingestion_run_id forward reference (table in 0004).
    ingestion_run_id    UUID,
    zone                TEXT     NOT NULL,
    storage_uri         TEXT     NOT NULL,
    format              TEXT     NOT NULL,
    crs                 TEXT,
    resolution          TEXT,
    bounds_json         JSON     NOT NULL DEFAULT '{}',
    sha256              TEXT,
    size_bytes          BIGINT,
    metadata_json       JSON     NOT NULL DEFAULT '{}',
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (zone IN ('raw', 'standardized', 'curated', 'serving', 'report'))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_file_asset_storage_uri
    ON catalog.file_asset (storage_uri);
CREATE INDEX IF NOT EXISTS ix_file_asset_run
    ON catalog.file_asset (ingestion_run_id);
