-- Per-project DB schema — reports.
--
-- Per docs/architecture/13_REPORTS.md and
-- docs/architecture/06_CANONICAL_DATA_MODEL.md.

-- ---- curated.report_definition ------------------------------------
-- Synced from the Python ``@report`` registry (M12).
CREATE TABLE IF NOT EXISTS curated.report_definition (
    slug                    TEXT     PRIMARY KEY,
    name                    TEXT     NOT NULL,
    category                TEXT,
    output_kind             TEXT     NOT NULL,
    languages_supported     JSON     NOT NULL DEFAULT '[]',
    inputs_json             JSON     NOT NULL DEFAULT '{}',
    parameters_json         JSON     NOT NULL DEFAULT '{}',
    metadata_json           JSON     NOT NULL DEFAULT '{}',
    synced_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (output_kind IN ('pdf', 'html', 'png', 'svg', 'csv', 'json'))
);

-- ---- curated.report_run -------------------------------------------
-- One render of one report (per language).
CREATE TABLE IF NOT EXISTS curated.report_run (
    id                          UUID     PRIMARY KEY,
    report_slug                 TEXT     NOT NULL REFERENCES curated.report_definition(slug),
    -- task_run_id references the control plane task_runs.id; cross-DB
    -- application-level reference (ADR 0003 §11).
    task_run_id                     UUID     NOT NULL,
    -- config_snapshot_id references project_config_snapshot.id in the
    -- global DB; cross-DB application-level reference.
    config_snapshot_id          UUID     NOT NULL,
    language                    TEXT     NOT NULL,
    parameters_json             JSON     NOT NULL DEFAULT '{}',
    sources_json                JSON     NOT NULL DEFAULT '{}',
    indicator_result_set_ids    JSON     NOT NULL DEFAULT '[]',
    -- output_asset_id references catalog.file_asset.id — application-
    -- level (cross-schema; DuckDB doesn't support cross-schema FKs).
    output_asset_id             UUID,
    status                      TEXT     NOT NULL,
    error                       TEXT,
    started_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at                TIMESTAMP,
    CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled'))
);

CREATE INDEX IF NOT EXISTS ix_report_run_status
    ON curated.report_run (status, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_report_run_slug
    ON curated.report_run (report_slug, language);
