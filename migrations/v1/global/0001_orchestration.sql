-- M1 first slice: projects + project_config_snapshot.
--
-- Per docs/architecture/02_DATABASE_ARCHITECTURE.md ("Global
-- orchestration DB") and docs/architecture/06_CANONICAL_DATA_MODEL.md
-- ("Global project_config_snapshot"). Forward-only, additive,
-- idempotent. Run-level + task-level orchestration tables (`runs`,
-- `tasks`) land in M6.

CREATE TABLE IF NOT EXISTS _migration (
    id          TEXT     PRIMARY KEY,
    applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    checksum    TEXT     NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id          UUID     PRIMARY KEY,
    codename    TEXT     NOT NULL UNIQUE,
    name        TEXT     NOT NULL,
    created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- v2 multi-tenancy reservation; nullable in v1.
    owner_id    TEXT
);

CREATE TABLE IF NOT EXISTS project_config_snapshot (
    id                       UUID      PRIMARY KEY,
    project_id               UUID      NOT NULL REFERENCES projects(id),
    config_version           INTEGER   NOT NULL,
    config_hash              TEXT      NOT NULL,
    -- Raw user intent (for re-edit / re-export):
    config_json              JSON      NOT NULL,
    -- Resolution-time expansion against the catalog (preset defaults
    -- merged, metadata frozen). Read by reports + indicator runs so
    -- bundled-catalog revisions don't retroactively change citations.
    -- See docs/architecture/04_CONFIGURATION_MANAGEMENT.md
    -- "Resolution rule".
    resolved_sources_json    JSON      NOT NULL,
    source                   TEXT      NOT NULL,  -- web_form | yaml_import | api | cli
    code_version             TEXT      NOT NULL,  -- <git-sha-short>[-dirty]/<package-version>
    created_by               TEXT,
    created_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Reproducibility key: identical (project, config_hash) is one snapshot.
CREATE UNIQUE INDEX IF NOT EXISTS ux_project_config_snapshot_hash
    ON project_config_snapshot (project_id, config_hash);

CREATE INDEX IF NOT EXISTS ix_project_config_snapshot_created
    ON project_config_snapshot (project_id, created_at DESC);
