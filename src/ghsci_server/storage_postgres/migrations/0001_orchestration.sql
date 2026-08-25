-- Global orchestration schema, Postgres edition.
--
-- Ported from src/ghsci/migrations/v1/global/0001_orchestration.sql (ADR 0007,
-- ADR 0008 P1a). The DuckDB baseline is the source of truth for WHAT this schema
-- means; this file is the same meaning expressed in Postgres, which is not always
-- the same text. Every deviation is one of three kinds, and each is marked:
--
--   [TYPE]    a type Postgres does better (JSONB, TIMESTAMPTZ) — decided 2026-08-25
--   [UNMIRROR] a DuckDB workaround this file must NOT copy (ADR 0007 invariant 4)
--   [SAME]    kept identical although Postgres offers an alternative, because the
--             alternative would change behaviour (invariant 1)
--
-- Unqualified names throughout: the adapter sets `search_path`, so the same file
-- creates a production schema or a throwaway per-test one.

-- ---- Project registry --------------------------------------------

CREATE TABLE projects (
    id          UUID     PRIMARY KEY,
    codename    TEXT     NOT NULL,
    name        TEXT     NOT NULL,
    -- [TYPE] TIMESTAMPTZ, not TIMESTAMP. The DuckDB column is naive and, until
    -- 2026-08-25, silently held the writing host's LOCAL wall time. Storing the
    -- instant is the point of this column; a naive one cannot.
    created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- [SAME] The length CHECK is kept even though the index below no longer needs
    -- it. It rejects owner_id = '' on both editions, so an application that tried
    -- to write one gets the same answer from either.
    owner_id    TEXT     CHECK (owner_id IS NULL OR length(owner_id) = 36),
    -- [TYPE] JSONB. Safe for parity: config_hash is computed by
    -- `hash_project_config` from the pydantic model, never from stored text, so
    -- JSONB's key reordering and whitespace normalisation cannot reach it.
    draft_config_json JSONB,
    origin_template_id            TEXT,
    origin_template_version       TEXT,
    origin_template_hash          TEXT,
    creation_idempotency_key      TEXT,
    creation_request_fingerprint  TEXT
);

-- [SAME] COALESCE, exactly as the baseline. This looked like a DuckDB workaround
-- and is not: it expresses "unowned rows share one namespace", which is a rule
-- about the data, not about the engine.
--
-- Postgres 15+ offers NULLS NOT DISTINCT, and using it here would have been a
-- silent behaviour change. Measured against the DuckDB baseline:
--
--   two unowned rows, NULL idempotency key      -> baseline ALLOWS
--   two unowned rows, same non-NULL key         -> baseline REJECTS
--
-- COALESCE gives both, because it folds only the OWNER while leaving the key's
-- NULLs distinct. NULLS NOT DISTINCT folds every column at once, so it would have
-- rejected the first case — and since nearly every project has a NULL idempotency
-- key, project creation would have failed from the second project onwards.
--
-- The length CHECK on owner_id above is therefore still load-bearing: '' must not
-- be writable, or a real '' owner would occupy the slot unowned rows fold into.
CREATE UNIQUE INDEX ux_projects_owner_codename
    ON projects (COALESCE(owner_id, ''), codename);

CREATE UNIQUE INDEX ux_projects_owner_idempotency
    ON projects (COALESCE(owner_id, ''), creation_idempotency_key);

CREATE INDEX ix_projects_owner ON projects (owner_id);

-- ---- Immutable config snapshot ------------------------------------

CREATE TABLE project_config_snapshot (
    id                       UUID      PRIMARY KEY,
    -- [UNMIRROR] A real foreign key. The baseline omits it and says why: "DuckDB
    -- v1.x blocks UPDATE/DELETE on a FK-referenced parent, which would break
    -- UPDATE projects (the web draft autosave)". That is an engine limitation,
    -- not a modelling decision, and Postgres does not have it.
    --
    -- This rejects only data that was already invalid — a snapshot for a project
    -- that does not exist — so an application that never wrote an orphan sees no
    -- difference. If the contract suite disagrees, it has found a real ordering
    -- assumption, and that is worth knowing rather than hiding.
    project_id               UUID      NOT NULL REFERENCES projects(id),
    config_version           INTEGER   NOT NULL,
    config_hash              TEXT      NOT NULL,
    config_json              JSONB     NOT NULL,
    resolved_sources_json    JSONB     NOT NULL,
    source                   TEXT      NOT NULL,
    code_version             TEXT      NOT NULL,
    created_by               TEXT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (source IN ('web_form', 'yaml_import', 'api', 'cli'))
);

CREATE UNIQUE INDEX ux_project_config_snapshot_hash
    ON project_config_snapshot (project_id, config_hash);

CREATE INDEX ix_project_config_snapshot_created
    ON project_config_snapshot (project_id, created_at DESC);

-- ---- Run lifecycle -----------------------------------------------

CREATE TABLE runs (
    id                  UUID      PRIMARY KEY,
    -- [UNMIRROR] Real FK, same reasoning as above.
    project_id          UUID      NOT NULL REFERENCES projects(id),
    config_snapshot_id  UUID      NOT NULL REFERENCES project_config_snapshot(id),
    kind                TEXT      NOT NULL,
    intent_json         JSONB     NOT NULL,
    -- [SAME] No FK: this references catalog.scenario in the PER-PROJECT database.
    -- A cross-database reference cannot be a foreign key on any engine.
    scenario_id         UUID,
    status              TEXT      NOT NULL,
    started_at          TIMESTAMPTZ,
    completed_at        TIMESTAMPTZ,
    error               TEXT,
    created_by          TEXT      NOT NULL,
    code_version        TEXT      NOT NULL,
    trace_context       TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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

CREATE INDEX ix_runs_project_created ON runs (project_id, created_at DESC);
CREATE INDEX ix_runs_status ON runs (status, created_at DESC);

-- ---- Task lifecycle ----------------------------------------------

CREATE TABLE tasks (
    id                       UUID      PRIMARY KEY,
    -- [UNMIRROR] Real FK. The baseline says "application-enforced: DuckDB blocks
    -- status updates on an FK-referenced run".
    run_id                   UUID      NOT NULL REFERENCES runs(id),
    kind                     TEXT      NOT NULL,
    node_ref                 TEXT      NOT NULL,
    depends_on_task_ids      JSONB     NOT NULL DEFAULT '[]',
    status                   TEXT      NOT NULL,
    -- [SAME] Cross-database references; not FKs on any engine.
    ingestion_run_id         UUID,
    indicator_result_set_id  UUID,
    report_run_id            UUID,
    started_at               TIMESTAMPTZ,
    completed_at             TIMESTAMPTZ,
    error                    TEXT,
    attempt                  INTEGER   NOT NULL DEFAULT 1,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (kind IN ('loader_step', 'indicator_compute', 'materialize')),
    CHECK (status IN (
        'pending', 'ready', 'running',
        'succeeded', 'failed', 'skipped', 'cancelled'
    ))
);

CREATE INDEX ix_tasks_run ON tasks (run_id);
CREATE INDEX ix_tasks_status ON tasks (status, created_at DESC);

-- [UNMIRROR] Partial index. The baseline settles for a (status, started_at)
-- composite and says why: "DuckDB does not support non-unique partial indexes".
-- The scan this serves looks only for stale `running` rows, so on Postgres the
-- index holds only those — a few rows rather than every task ever created.
CREATE INDEX ix_tasks_running_started
    ON tasks (started_at) WHERE status = 'running';

-- ---- Materialized map-layer manifest -----------------------------

CREATE TABLE project_layers_manifest (
    project_id     UUID        NOT NULL REFERENCES projects(id),
    version        TEXT        NOT NULL,
    manifest_json  JSONB       NOT NULL,
    built_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (project_id, version)
);

CREATE INDEX ix_project_layers_manifest_built
    ON project_layers_manifest (project_id, built_at DESC);

-- ---- Durable failure diagnostics ---------------------------------

CREATE TABLE incidents (
    id                      UUID      PRIMARY KEY,
    -- [SAME] No FK on project_id. An incident is a diagnostic record and must
    -- survive whatever it describes; a FK would make the failure path depend on
    -- the integrity of the thing that just failed.
    project_id              UUID      NOT NULL,
    run_id                  UUID,
    task_id                 UUID,
    occurred_at             TIMESTAMPTZ NOT NULL,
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
    runtime_versions_json   JSONB     NOT NULL,
    diagnostic_context_json JSONB     NOT NULL,
    log_artifact_uri        TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_incidents_project ON incidents (project_id);
CREATE INDEX ix_incidents_run ON incidents (run_id);
