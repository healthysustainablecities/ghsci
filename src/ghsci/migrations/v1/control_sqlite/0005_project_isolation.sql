-- Project isolation records. See docs/architecture/21_MULTI_USER.md §7.2.
--
-- These are project OPERATIONAL records, not identity: they describe files
-- and projects, they participate in project lifecycle (delete/reset), and
-- they must NOT live in a database whose defining property is surviving every
-- reset. So they land here, in the control plane, and the identity series
-- (migrations/v1/auth/0001_identity.sql) is left alone — it is already
-- applied and is never edited.
--
-- Same conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits, INTEGER 0/1 booleans, no
-- triggers (the migration splitter cannot parse a CREATE TRIGGER body).

-- The ONLY way a pre-cutover snapshot path resolves after uploads are
-- re-rooted per user (§6.1a). "Read-only access to the old flat directory"
-- was rejected as an isolation model: read-only is an integrity control, not
-- an authorization control — it would still let any user reference another
-- user's historical file. A mapping is owner- AND project-bound, and the
-- resolver accepts a legacy path only on an exact hit, never because the path
-- happens to sit under the old root.
CREATE TABLE legacy_upload_mapping (
    id              TEXT NOT NULL PRIMARY KEY,
    project_id      TEXT NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    owner_id        TEXT NOT NULL,
    -- The path as recorded in the immutable snapshot, resolved and
    -- canonicalised at migration time.
    canonical_path  TEXT NOT NULL,
    -- Where the file now lives, under the owner's root.
    resolved_path   TEXT NOT NULL,
    content_sha256  TEXT,
    created_at      TEXT NOT NULL
) STRICT;

-- One mapping per (project, historical path): re-running the migration is
-- idempotent rather than duplicating rows.
CREATE UNIQUE INDEX ux_legacy_upload_mapping_path
    ON legacy_upload_mapping (project_id, canonical_path);

CREATE INDEX ix_legacy_upload_mapping_owner
    ON legacy_upload_mapping (owner_id);

-- Ownership transfer is a durable, resumable OPERATION (§6.5), not a single
-- UPDATE: it spans the filesystem, DuckDB and SQLite, so it cannot be one
-- database transaction. The ledger is what makes a crash resumable and a
-- partial transfer diagnosable instead of silently half-applied.
CREATE TABLE ownership_transfer_operation (
    id               TEXT NOT NULL PRIMARY KEY,
    project_id       TEXT NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    src_owner_id     TEXT,
    dst_owner_id     TEXT NOT NULL,
    -- pending → uploads_copied → config_updated → duck_updated → mirrored
    --         → verified → done ; plus failed / compensated.
    state            TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN (
            'pending', 'uploads_copied', 'config_updated', 'duck_updated',
            'mirrored', 'verified', 'done', 'failed', 'compensated'
        )),
    -- Retrying the same logical transfer must not start a second operation.
    idempotency_key  TEXT NOT NULL UNIQUE,
    error            TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    completed_at     TEXT
) STRICT;

CREATE INDEX ix_ownership_transfer_project
    ON ownership_transfer_operation (project_id, created_at DESC);

-- Per-file record so a resume knows what is already safely copied and never
-- re-copies (or, worse, half-copies) an asset.
CREATE TABLE ownership_transfer_asset (
    operation_id    TEXT NOT NULL
        REFERENCES ownership_transfer_operation(id) ON DELETE CASCADE,
    src_path        TEXT NOT NULL,
    dst_path        TEXT NOT NULL,
    content_sha256  TEXT,
    copied_at       TEXT,
    PRIMARY KEY (operation_id, src_path)
) STRICT;
