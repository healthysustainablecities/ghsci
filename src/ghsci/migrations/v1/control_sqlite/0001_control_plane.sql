-- Control plane, baseline. See docs/adr/0003-server-owned-project-workflow.md.
--
-- This is a FRESH baseline, not a translation of the nine DuckDB global
-- migrations. The clean start (ADR D3) means there is nothing to replay: the
-- end state is stated once, and the SQLite `_migration` ledger begins at zero.
-- Three DuckDB rebuild migrations (0005, 0006, 0009) and the FK-repair
-- migration that one of them made necessary simply do not exist here.
--
-- `runs` and `tasks` are deliberately absent. They are superseded by
-- `phase_runs` and `task_runs` in the workflow baseline (ADR D4).
--
-- Conventions, frozen in storage/sqlite/_serde.py and relied on by every
-- repository:
--   * UUIDs are lowercase hex TEXT with dashes.
--   * Timestamps are UTC ISO-8601 TEXT with exactly six fractional digits, so
--     lexical order equals chronological order.
--   * JSON is canonical (sorted keys, tight separators) TEXT.
--   * Booleans are INTEGER 0/1 — STRICT tables have no boolean type.
--
-- Every table is STRICT: a type mismatch is an error at write time rather than
-- a silently coerced value discovered months later.

CREATE TABLE projects (
    id                 TEXT NOT NULL PRIMARY KEY,
    -- NOT globally UNIQUE: codenames are unique per OWNER (21_MULTI_USER.md
    -- §6.3), enforced by the two partial indexes below. A global UNIQUE meant
    -- two users instantiating the same template both wanted `las-palmas` and
    -- the second was silently renamed `las-palmas_2` — permanently, over a
    -- project they could not even see.
    codename           TEXT NOT NULL,
    name               TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    owner_id           TEXT,
    -- The autosaved partial draft. Deliberately permissive and NOT validated as
    -- a full ProjectConfig; completeness is enforced when a snapshot is frozen.
    -- See 04_CONFIGURATION_MANAGEMENT.md "Draft vs snapshot".
    draft_config_json  TEXT,
    -- Template provenance (§6.4). The hash is of the template BEFORE
    -- personalization; the instantiated config differs by name and codename,
    -- and the project's own config hash is recorded with its first snapshot.
    origin_template_id            TEXT,
    origin_template_version       TEXT,
    origin_template_hash          TEXT,
    -- Instantiation idempotency. The fingerprint is what turns a replayed
    -- request into "the same project", and a DIFFERENT request reusing a key
    -- into a 409 rather than a silent second project.
    creation_idempotency_key      TEXT,
    creation_request_fingerprint  TEXT
) STRICT;

-- Owner-scoped uniqueness in two halves, because SQL NULLs do not compare
-- equal: a single `UNIQUE(owner_id, codename)` would let two unowned legacy
-- rows share a codename, which is exactly the pre-cutover state this has to
-- keep clean. The authoritative DuckDB tier expresses the same rule as one
-- COALESCE expression index — DuckDB 1.5.5 rejects partial indexes outright.
CREATE UNIQUE INDEX ux_projects_owner_codename
    ON projects (owner_id, codename)
    WHERE owner_id IS NOT NULL;

CREATE UNIQUE INDEX ux_projects_legacy_codename
    ON projects (codename)
    WHERE owner_id IS NULL;

-- Replaying an instantiation must find the project it already created rather
-- than making a second one. Per owner, and only where a key exists — projects
-- created by any other route carry none.
CREATE UNIQUE INDEX ux_projects_owner_idempotency
    ON projects (owner_id, creation_idempotency_key)
    WHERE creation_idempotency_key IS NOT NULL;

CREATE INDEX ix_projects_owner ON projects (owner_id);

CREATE TABLE project_config_snapshot (
    id                     TEXT    NOT NULL PRIMARY KEY,
    project_id             TEXT    NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    config_version         INTEGER NOT NULL,
    config_hash            TEXT    NOT NULL,
    config_json            TEXT    NOT NULL,
    resolved_sources_json  TEXT    NOT NULL,
    source                 TEXT    NOT NULL
        CHECK (source IN ('web_form', 'yaml_import', 'api', 'cli')),
    code_version           TEXT    NOT NULL,
    created_by             TEXT,
    created_at             TEXT    NOT NULL
) STRICT;

-- Re-freezing an unchanged config returns the existing snapshot rather than
-- minting a second one; this index is what makes that a database guarantee
-- instead of a read-before-write race.
CREATE UNIQUE INDEX ux_project_config_snapshot_hash
    ON project_config_snapshot (project_id, config_hash);

CREATE INDEX ix_project_config_snapshot_created
    ON project_config_snapshot (project_id, created_at DESC);

CREATE TABLE project_layers_manifest (
    project_id     TEXT NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    -- The manifest is keyed by the config hash that produced it, so a config
    -- change yields a different version rather than overwriting in place.
    version        TEXT NOT NULL,
    manifest_json  TEXT NOT NULL,
    built_at       TEXT NOT NULL,
    PRIMARY KEY (project_id, version)
) STRICT;

CREATE INDEX ix_project_layers_manifest_built
    ON project_layers_manifest (project_id, built_at DESC);

CREATE TABLE incidents (
    id                       TEXT    NOT NULL PRIMARY KEY,
    project_id               TEXT    NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    -- These identifiers point at the executor-compatible phase/task ids. They
    -- are application-level references because incident recording must remain
    -- possible while recovering an incomplete workflow transaction.
    run_id                   TEXT,
    task_id                  TEXT,
    occurred_at              TEXT    NOT NULL,
    severity                 TEXT    NOT NULL
        CHECK (severity IN ('error', 'fatal')),
    error_code               TEXT    NOT NULL,
    error_subtype            TEXT,
    component                TEXT    NOT NULL,
    operation                TEXT    NOT NULL,
    user_message             TEXT    NOT NULL,
    technical_summary        TEXT    NOT NULL,
    retryable                INTEGER NOT NULL CHECK (retryable IN (0, 1)),
    database_invalidated     INTEGER NOT NULL CHECK (database_invalidated IN (0, 1)),
    code_version             TEXT    NOT NULL,
    runtime_versions_json    TEXT    NOT NULL,
    diagnostic_context_json  TEXT    NOT NULL,
    log_artifact_uri         TEXT,
    created_at               TEXT    NOT NULL
) STRICT;

CREATE INDEX ix_incidents_project
    ON incidents (project_id, occurred_at DESC, created_at DESC, id DESC);
CREATE INDEX ix_incidents_run ON incidents (run_id);
