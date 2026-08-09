-- Global orchestration DB schema.
--
-- Per docs/architecture/02_DATABASE_ARCHITECTURE.md ("Global
-- orchestration DB"), docs/architecture/06_CANONICAL_DATA_MODEL.md
-- ("Global project_config_snapshot"), and
-- docs/architecture/12_ORCHESTRATION.md ("Run model" / "Task model").
--
-- This is a clean baseline. Idempotency is owned by the migration ledger;
-- unguarded CREATE statements deliberately expose a malformed partial schema.
-- Schema-qualified table names; UUIDv7 chosen client-side
-- (DuckDB has no native UUIDv7 generator).
--
-- Cross-DB references on the tasks table (``ingestion_run_id``,
-- ``indicator_result_set_id``, ``report_run_id``) are application-
-- level identifiers, NOT database-enforced foreign keys: those rows
-- live in the per-project spatial DB. The orchestrator's reconciliation
-- pass on startup keeps the cross-DB chain consistent (per
-- 02_DATABASE_ARCHITECTURE.md "Cross-DB references and transaction
-- policy").

-- The ``_migration`` tracking table is owned by ``MigrationRunner``
-- and created before any migration body runs (see
-- src/ghsci/storage/duckdb/migrations.py). Don't redeclare it here.

-- ---- Project registry --------------------------------------------

CREATE TABLE projects (
    id          UUID     PRIMARY KEY,
    -- NOT globally UNIQUE: codenames are unique per OWNER (21_MULTI_USER.md
    -- §6.3), enforced by the expression index below.
    codename    TEXT     NOT NULL,
    name        TEXT     NOT NULL,
    created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- NULL means an unowned legacy row. The length CHECK is not cosmetic: the
    -- index below folds unowned rows into the '' namespace via COALESCE, so an
    -- owner_id of '' would occupy the slot a genuine unowned row needs and the
    -- first writer would win. A real owner id is a UUID, so requiring the
    -- canonical 36-character form makes that collision unrepresentable.
    owner_id    TEXT     CHECK (owner_id IS NULL OR length(owner_id) = 36),
    draft_config_json JSON,
    -- Template provenance and instantiation idempotency (§6.4); see the
    -- control-plane baseline for what each column means.
    origin_template_id            TEXT,
    origin_template_version       TEXT,
    origin_template_hash          TEXT,
    creation_idempotency_key      TEXT,
    creation_request_fingerprint  TEXT
);

-- The SQLite control plane states this rule as two partial indexes. DuckDB
-- 1.5.5 cannot: `CREATE UNIQUE INDEX ... WHERE ...` raises
-- `NotImplementedException: Creating partial indexes is not supported`.
-- Verified against the pinned version, along with the three behaviours that
-- matter: a same-owner duplicate is rejected, two unowned rows sharing a
-- codename are rejected, and two different owners may hold the same codename.
CREATE UNIQUE INDEX ux_projects_owner_codename
    ON projects (COALESCE(owner_id, ''), codename);

CREATE UNIQUE INDEX ux_projects_owner_idempotency
    ON projects (COALESCE(owner_id, ''), creation_idempotency_key);

CREATE INDEX ix_projects_owner ON projects (owner_id);

-- ---- Immutable config snapshot ------------------------------------

CREATE TABLE project_config_snapshot (
    id                       UUID      PRIMARY KEY,
    -- Application-level reference, NOT a DB-enforced FK: DuckDB v1.x blocks
    -- UPDATE/DELETE on a FK-referenced parent, which would break `UPDATE projects`
    -- (the web draft autosave) once a snapshot exists. Same reasoning as the
    -- cross-DB references above. Integrity is enforced
    -- at the application layer (snapshots are only created for an existing project
    -- inside `create_snapshot` / `open_apply_atomic`, single-writer).
    project_id               UUID      NOT NULL,
    config_version           INTEGER   NOT NULL,
    config_hash              TEXT      NOT NULL,
    -- Raw user intent (for re-edit / re-export).
    config_json              JSON      NOT NULL,
    -- Resolution-time expansion against the catalog (preset defaults
    -- merged, metadata frozen). Reports + indicator runs read this
    -- column so bundled-catalog revisions don't retroactively change
    -- the metadata an old snapshot cites. See
    -- docs/architecture/04_CONFIGURATION_MANAGEMENT.md "Resolution rule".
    resolved_sources_json    JSON      NOT NULL,
    source                   TEXT      NOT NULL,  -- web_form | yaml_import | api | cli
    code_version             TEXT      NOT NULL,  -- <git-sha-short>[-dirty]/<package-version>
    created_by               TEXT,
    created_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (source IN ('web_form', 'yaml_import', 'api', 'cli'))
);

CREATE UNIQUE INDEX ux_project_config_snapshot_hash
    ON project_config_snapshot (project_id, config_hash);

CREATE INDEX ix_project_config_snapshot_created
    ON project_config_snapshot (project_id, created_at DESC);

-- ---- Run lifecycle (per 12_ORCHESTRATION.md "Run model") ----------

CREATE TABLE runs (
    id                  UUID      PRIMARY KEY,
    -- Application-level reference, NOT a DB-enforced FK (see project_config_snapshot
    -- above): a FK here blocks `UPDATE projects` once a run exists, breaking the web
    -- draft autosave. Integrity is enforced at the application layer.
    project_id          UUID      NOT NULL,
    config_snapshot_id  UUID      NOT NULL REFERENCES project_config_snapshot(id),
    -- Legacy executor vocabulary retained only while the workflow adapter still
    -- calls this repository; values use the professional phase names.
    kind                TEXT      NOT NULL,
    intent_json         JSON      NOT NULL,
    -- baseline = NULL; references catalog.scenario.id in the per-project DB
    -- (application-level reference; not a DB FK).
    scenario_id         UUID,
    -- Closed enum: pending | running | succeeded | partial_success | failed | cancelled.
    status              TEXT      NOT NULL,
    started_at          TIMESTAMP,
    completed_at        TIMESTAMP,
    error               TEXT,
    created_by          TEXT      NOT NULL,
    code_version        TEXT      NOT NULL,
    -- W3C traceparent from the originating HTTP request; propagates as
    -- the parent trace ID for every OpenLineage event the run emits.
    trace_context       TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (kind IN (
        'data_preparation',
        'partial_data_preparation',
        'indicator_computation',
        'report_generation',
        'analysis'
    )),
    CHECK (status IN (
        'pending', 'running', 'succeeded',
        'partial_success', 'failed', 'cancelled'
    ))
);

CREATE INDEX ix_runs_project_created
    ON runs (project_id, created_at DESC);
CREATE INDEX ix_runs_status
    ON runs (status, created_at DESC);

-- ---- Task lifecycle (per 12_ORCHESTRATION.md "Task model") --------

CREATE TABLE tasks (
    id                       UUID      PRIMARY KEY,
    -- Application-enforced: DuckDB blocks status updates on an FK-referenced
    -- run, while task insertion validates the run inside the same writer.
    run_id                   UUID      NOT NULL,
    -- Closed enum: loader_step | indicator_compute | materialize.
    kind                     TEXT      NOT NULL,
    -- For loader_step: <provider>.<integration_role>.<transformation_step>.
    -- For indicator_compute: indicator slug.
    -- For materialize: indicator slug + materialization kind.
    node_ref                 TEXT      NOT NULL,
    depends_on_task_ids      JSON      NOT NULL DEFAULT '[]',
    -- Closed enum: pending | ready | running | succeeded | failed | skipped | cancelled.
    status                   TEXT      NOT NULL,
    -- Cross-DB application-level references; NOT REFERENCES because
    -- the target rows live in the per-project spatial DB.
    ingestion_run_id         UUID,
    indicator_result_set_id  UUID,
    report_run_id            UUID,
    started_at               TIMESTAMP,
    completed_at             TIMESTAMP,
    error                    TEXT,
    attempt                  INTEGER   NOT NULL DEFAULT 1,
    created_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (kind IN ('loader_step', 'indicator_compute', 'materialize')),
    CHECK (status IN (
        'pending', 'ready', 'running',
        'succeeded', 'failed', 'skipped', 'cancelled'
    ))
);

CREATE INDEX ix_tasks_run
    ON tasks (run_id);
CREATE INDEX ix_tasks_status
    ON tasks (status, created_at DESC);
-- Reconciliation pass scans for stale `running` rows; the
-- (status, started_at) composite is good enough — DuckDB does
-- not support non-unique partial indexes.
CREATE INDEX ix_tasks_status_started
    ON tasks (status, started_at);

-- ---- Materialized map-layer manifest -----------------------------

CREATE TABLE project_layers_manifest (
    project_id     UUID       NOT NULL,
    version        TEXT       NOT NULL,
    manifest_json  JSON       NOT NULL,
    built_at       TIMESTAMP  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (project_id, version)
);

CREATE INDEX ix_project_layers_manifest_built
    ON project_layers_manifest (project_id, built_at DESC);

-- ---- Durable failure diagnostics ---------------------------------

CREATE TABLE incidents (
    id                      UUID      PRIMARY KEY,
    project_id              UUID      NOT NULL,
    run_id                  UUID,
    task_id                 UUID,
    occurred_at             TIMESTAMP NOT NULL,
    severity                TEXT      NOT NULL CHECK (severity IN ('error', 'fatal')),
    error_code              TEXT      NOT NULL,
    error_subtype           TEXT,
    component               TEXT      NOT NULL,
    operation               TEXT      NOT NULL,
    user_message            TEXT      NOT NULL,
    technical_summary       TEXT      NOT NULL,
    retryable               BOOLEAN   NOT NULL,
    database_invalidated    BOOLEAN   NOT NULL,
    code_version            TEXT      NOT NULL,
    runtime_versions_json   JSON      NOT NULL,
    diagnostic_context_json JSON      NOT NULL,
    log_artifact_uri        TEXT,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_incidents_project ON incidents (project_id);
CREATE INDEX ix_incidents_run ON incidents (run_id);
