-- Clean-start cache catalog. Payloads are immutable filesystem generations;
-- SQLite atomically selects the one visible to readers.

CREATE TABLE cache_sources (
    id                   TEXT NOT NULL PRIMARY KEY,
    provider             TEXT NOT NULL,
    source_key           TEXT NOT NULL,
    source_uri           TEXT NOT NULL,
    selector_fingerprint TEXT NOT NULL,
    upstream_validator   TEXT,
    checked_at           TEXT,
    metadata_json        TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    UNIQUE (provider, source_key)
) STRICT;

CREATE TABLE cache_project_sources (
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    loader_role     TEXT NOT NULL,
    provider        TEXT NOT NULL,
    source_key      TEXT NOT NULL,
    identity_sha256 TEXT NOT NULL,
    selected_at     TEXT NOT NULL,
    PRIMARY KEY (project_id, loader_role),
    FOREIGN KEY (provider, source_key)
        REFERENCES cache_sources(provider, source_key) ON DELETE RESTRICT
) STRICT;

CREATE TABLE cache_artifacts (
    artifact_key         TEXT NOT NULL PRIMARY KEY,
    artifact_kind        TEXT NOT NULL,
    active_generation_id TEXT
        REFERENCES cache_artifact_generations(generation_id)
        DEFERRABLE INITIALLY DEFERRED,
    last_accessed_at     TEXT NOT NULL
) STRICT;

CREATE TABLE cache_artifact_generations (
    generation_id       TEXT NOT NULL PRIMARY KEY,
    artifact_key        TEXT NOT NULL
        REFERENCES cache_artifacts(artifact_key) ON DELETE CASCADE,
    producer            TEXT NOT NULL,
    producer_version    TEXT NOT NULL,
    landing_path        TEXT NOT NULL UNIQUE,
    input_manifest_json TEXT NOT NULL,
    state               TEXT NOT NULL CHECK (state IN ('ready', 'corrupt', 'evicting')),
    size_bytes          INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
    created_at          TEXT NOT NULL,
    retired_at          TEXT,
    verified_at         TEXT,
    metadata_json       TEXT NOT NULL DEFAULT '{}'
) STRICT;

CREATE INDEX ix_cache_generations_retention
    ON cache_artifact_generations (state, created_at);

CREATE TABLE cache_artifact_members (
    generation_id TEXT NOT NULL
        REFERENCES cache_artifact_generations(generation_id) ON DELETE CASCADE,
    member_name    TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    size_bytes     INTEGER NOT NULL CHECK (size_bytes >= 0),
    role           TEXT NOT NULL DEFAULT 'data',
    PRIMARY KEY (generation_id, member_name)
) STRICT;

CREATE INDEX ix_cache_artifact_members_content
    ON cache_artifact_members (content_sha256);

CREATE TABLE cache_leases (
    cache_key    TEXT NOT NULL PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    acquired_at  TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL
) STRICT;

CREATE INDEX ix_cache_leases_expiry ON cache_leases (expires_at);
