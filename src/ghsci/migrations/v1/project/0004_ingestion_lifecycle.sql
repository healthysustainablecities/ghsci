-- Per-project DB schema — ingestion lifecycle.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md
-- "catalog.ingestion_run" and "catalog.ingestion_quarantine".
--
-- Idempotency-key uniqueness for (running, succeeded) rows is
-- **enforced at the repository layer** —
-- IngestionRunRepository.start_ingestion_run does the read-modify-
-- write inside the per-project single-writer transaction (DuckDB
-- v1.5 doesn't support partial unique indexes; see 02_DATABASE_-
-- ARCHITECTURE.md). PostgreSQL gets the partial unique index.

CREATE TABLE IF NOT EXISTS catalog.ingestion_run (
    id                       UUID     PRIMARY KEY,
    source_id                UUID     NOT NULL REFERENCES catalog.data_source(id),
    orchestrator             TEXT     NOT NULL,
    -- phase_run_id references the control plane phase_runs.id; cross-DB
    -- application-level reference, not a DB FK.
    phase_run_id             UUID     NOT NULL,
    transformation_step      TEXT     NOT NULL,
    code_version             TEXT     NOT NULL,
    idempotency_key          TEXT     NOT NULL,
    source_content_sha256    TEXT,
    status                   TEXT     NOT NULL,
    started_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at             TIMESTAMP,
    parameters_json          JSON     NOT NULL DEFAULT '{}',
    details_json             JSON     NOT NULL DEFAULT '{}',
    error                    TEXT,
    -- config_snapshot_id references project_config_snapshot.id in the
    -- global DB; cross-DB application-level reference.
    config_snapshot_id       UUID     NOT NULL,
    CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled'))
);

CREATE INDEX IF NOT EXISTS ix_ingestion_run_source_status
    ON catalog.ingestion_run (source_id, status, started_at);
-- For the duplicate-run guard: the repository scans by idempotency_key
-- and filters status='running'/'succeeded' in the application layer.
CREATE INDEX IF NOT EXISTS ix_ingestion_run_idempotency
    ON catalog.ingestion_run (idempotency_key, status);

-- ---- catalog.ingestion_quarantine ---------------------------------
-- Records that failed validation during ingestion. Append-only;
-- writes share the ingestion_run.complete_ingestion_run transaction.
CREATE TABLE IF NOT EXISTS catalog.ingestion_quarantine (
    id                          UUID     PRIMARY KEY,
    ingestion_run_id            UUID     NOT NULL REFERENCES catalog.ingestion_run(id),
    record_kind                 TEXT     NOT NULL,
    target_feature_type_slug    TEXT,
    target_attribute_key        TEXT,
    payload_json                JSON     NOT NULL DEFAULT '{}',
    error_code                  TEXT     NOT NULL,
    error_detail                TEXT,
    expectation_id              TEXT,
    created_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (record_kind IN ('feature', 'observation', 'asset', 'tabular_row')),
    CHECK (error_code IN (
        'geometry_invalid',
        'geometry_empty',
        'geometry_off_region',
        'crs_mismatch',
        'null_required_field',
        'value_out_of_range',
        'unique_violation',
        'referential_integrity_violation',
        'schema_mismatch',
        'parse_error',
        'loader_specific'
    ))
);

CREATE INDEX IF NOT EXISTS ix_quarantine_run_code
    ON catalog.ingestion_quarantine (ingestion_run_id, error_code);
