-- Global orchestration schema, Postgres edition.
--
-- Ported from src/ghsci/migrations/v1/global/0001_orchestration.sql (ADR 0007,
-- ADR 0008 P1a). The DuckDB baseline is the source of truth for WHAT this schema
-- means; this file is the same meaning expressed in Postgres, which is not always
-- the same text. Every deviation is one of four kinds, and each is marked:
--
--   [TYPE]    a type Postgres does better (JSONB, TIMESTAMPTZ, ENUM)
--   [UNMIRROR] a DuckDB workaround this file must NOT copy (ADR 0007 invariant 4)
--   [PG]      something Postgres needs that DuckDB gave for free, or offers that
--             DuckDB has no form of at all
--   [SAME]    kept identical although Postgres offers an alternative, because the
--             alternative would change behaviour (invariant 1)
--
-- Unqualified names throughout: the adapter sets `search_path`, so the same file
-- creates a production schema or a throwaway per-test one.

-- ---- Lifecycle vocabularies --------------------------------------
--
-- [TYPE] Native ENUM, not the baseline's TEXT + CHECK (... IN ...). DuckDB has an
-- ENUM too, but the baseline could not use it: DuckDB's ENUM is a physical type
-- whose value list cannot be extended without rewriting the column, so a
-- vocabulary still in flux had to stay TEXT. Postgres has neither restriction —
-- `ALTER TYPE ... ADD VALUE` and `RENAME VALUE` are catalog-only and take no
-- table lock — so the reason for TEXT does not survive the port.
--
-- What this buys, concretely:
--   * 4 bytes fixed instead of a varlena. `tasks` carries two of these, so
--     'indicator_compute' + 'succeeded' costs 28 bytes a row as TEXT and 8 here.
--   * ix_tasks_status and ix_runs_status shrink by the same ratio, and integer
--     comparison replaces collation-aware string comparison in every scan.
--   * A bad value is rejected by the type, and the error names the valid ones
--     rather than only naming the constraint that failed.
--
-- The one thing Postgres cannot do cheaply is REMOVE a value: that needs a new
-- type and a table rewrite. Accepted deliberately — these tables hold thousands
-- of rows, not billions, and a retired status has to be migrated out of the
-- existing data anyway, which is the expensive half either way.
--
-- DECLARATION ORDER IS SEMANTIC. An enum compares by declaration order, so these
-- are declared in lifecycle order: `ORDER BY status` means progression rather
-- than alphabet, and `status < 'succeeded'` is a legible way to say "not done".
-- That is a real difference from the baseline, where the same clause sorts
-- 'cancelled' first. No query sorts or ranges on these columns today (checked
-- across src/ and tests/), so nothing changes meaning now; add new values with
-- `BEFORE`/`AFTER` rather than appending, or the order stops being true.
--
-- ADAPTER OBLIGATION, measured with psycopg 3 rather than assumed. Every port in
-- storage/interfaces types these as `Literal["pending", ...]`, i.e. plain `str` —
-- there is no Python Enum to map onto, and inventing one would change both
-- editions' ports for no gain. Sending and reading `str` already works, including
-- `WHERE status = ANY(%s)` with a list of `str`. But a BINARY cursor returns
-- `b'pending'` rather than `'pending'`, because psycopg has no binary loader for
-- an OID it has never seen — a silently wrong type on the fast path, not an
-- error. Connection setup must register `TextLoader` and `TextBinaryLoader` for
-- each enum OID, read from `pg_type` at connect time: CREATE TYPE assigns those
-- OIDs, so they differ per schema and cannot be hardcoded.

CREATE TYPE config_source AS ENUM ('web_form', 'yaml_import', 'api', 'cli');

CREATE TYPE run_kind AS ENUM (
    'data_preparation',
    'partial_data_preparation',
    'indicator_computation',
    'report_generation',
    'analysis'
);

CREATE TYPE run_status AS ENUM (
    'pending', 'running', 'succeeded',
    'partial_success', 'failed', 'cancelled'
);

CREATE TYPE task_kind AS ENUM ('loader_step', 'indicator_compute', 'materialize');

CREATE TYPE task_status AS ENUM (
    'pending', 'ready', 'running',
    'succeeded', 'failed', 'skipped', 'cancelled'
);

CREATE TYPE incident_severity AS ENUM ('error', 'fatal');

-- ---- Project registry --------------------------------------------

-- [SAME] `id UUID` with no DEFAULT, exactly as the baseline: every row id is
-- generated client-side by `ghsci.storage.ids.new_row_id` (UUIDv7).
--
-- Postgres 18 has a native `uuidv7()` and `DEFAULT uuidv7()` looks like the
-- obvious improvement here. It is not, for reasons that have nothing to do with
-- mirroring DuckDB: `tasks.id` is a uuid5 derived from (run_id, node_ref) so a
-- restarted run replans onto the same durable task identities rather than
-- forking a parallel DAG, and `orchestration.dag` fills `depends_on_task_ids`
-- with its siblings' ids before anything is written — a server-generated id
-- cannot be content-derived and does not exist yet at the point it is needed.
-- Moving only SOME tables to a server default would leave the two editions with
-- different write paths (`INSERT ... RETURNING` here, pre-generation there) for
-- no gain. See the `new_row_id` docstring for the full argument.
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

-- [PG] Partial. DuckDB has no non-unique partial index, so the baseline indexes
-- every row; here the index holds only OWNED projects. That is the whole point on
-- the community edition, where authentication is off and owner_id is NULL for
-- essentially every row — the baseline's index is then a full-size structure that
-- answers no query. `UPDATE projects SET owner_id = ? WHERE owner_id IS NULL`
-- (the --adopt-unowned bootstrap) cannot use it and does not want to: it touches
-- every row once, and a sequential scan is the right plan for that.
CREATE INDEX ix_projects_owner ON projects (owner_id) WHERE owner_id IS NOT NULL;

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
    source                   config_source NOT NULL,
    code_version             TEXT      NOT NULL,
    created_by               TEXT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    -- [SAME] This one the baseline already has; it is the FK whose presence forces
    -- DuckDB's two-transaction delete (storage/duckdb/backend.py:878). Postgres
    -- needs no such split, but the constraint itself is unchanged.
    config_snapshot_id  UUID      NOT NULL REFERENCES project_config_snapshot(id),
    kind                run_kind  NOT NULL,
    intent_json         JSONB     NOT NULL,
    -- [SAME] No FK: this references catalog.scenario in the PER-PROJECT database.
    -- A cross-database reference cannot be a foreign key on any engine.
    scenario_id         UUID,
    status              run_status NOT NULL,
    started_at          TIMESTAMPTZ,
    completed_at        TIMESTAMPTZ,
    error               TEXT,
    created_by          TEXT      NOT NULL,
    code_version        TEXT      NOT NULL,
    trace_context       TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [PG] No `fillfactor` here or on `tasks`, deliberately, and this note exists
-- because the opposite looks obvious. Both tables are update-heavy — three and
-- four UPDATE sites, all of them status transitions — which is the usual argument
-- for leaving free space so an update can be a HOT one. It does not apply: HOT
-- requires that the update touch no INDEXED column, and `status` is indexed on
-- both (ix_runs_status, ix_tasks_status, ix_tasks_running_started). Every one of
-- those updates changes `status`, so none of them can ever be HOT, and a lower
-- fillfactor would buy 15% more pages for nothing. Revisit only if the status
-- indexes go away.
CREATE INDEX ix_runs_project_created ON runs (project_id, created_at DESC);

-- [PG] Postgres indexes only the REFERENCED side of a foreign key; DuckDB builds
-- an ART index on the referencing column itself, so the baseline gets this for
-- free and never had to write it down. Without it every delete of a config
-- snapshot sequentially scans `runs` to prove no child references it — and
-- project deletion deletes every snapshot the project ever had, one statement
-- each. The other referencing columns are already covered by an index whose
-- leading column they are (ix_runs_project_created, ix_tasks_run, and the
-- manifest's primary key); this one was the only uncovered FK.
CREATE INDEX ix_runs_config_snapshot ON runs (config_snapshot_id);
CREATE INDEX ix_runs_status ON runs (status, created_at DESC);

-- ---- Task lifecycle ----------------------------------------------

CREATE TABLE tasks (
    id                       UUID      PRIMARY KEY,
    -- [UNMIRROR] Real FK. The baseline says "application-enforced: DuckDB blocks
    -- status updates on an FK-referenced run".
    run_id                   UUID      NOT NULL REFERENCES runs(id),
    kind                     task_kind NOT NULL,
    node_ref                 TEXT      NOT NULL,
    depends_on_task_ids      JSONB     NOT NULL DEFAULT '[]',
    status                   task_status NOT NULL,
    -- [SAME] Cross-database references; not FKs on any engine.
    ingestion_run_id         UUID,
    indicator_result_set_id  UUID,
    report_run_id            UUID,
    started_at               TIMESTAMPTZ,
    completed_at             TIMESTAMPTZ,
    error                    TEXT,
    attempt                  INTEGER   NOT NULL DEFAULT 1,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    severity                incident_severity NOT NULL,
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
