-- A project's sealed secrets: the key a pasted timetable link carries in its
-- query string (plan GTFS-5). See docs/architecture/16_SECURITY_AND_DEPLOYMENT.md.
--
-- Kept apart from the project's configuration so that no draft, export,
-- snapshot or stored run holds one. Only ciphertexts are stored: AES-256-GCM
-- under the deployment's link ring (gtfs.link_secret_keys), the project, the
-- name, the link and the key version as associated data, so a row copied to
-- another project or name does not open.
--
-- Project OPERATIONAL records, so here rather than in the identity series (the
-- placement rule of 0005_project_isolation.sql): they go with the project's
-- deletion (delete_project_records) and with a factory reset (purge_global_state).
-- NOT a foreign key to projects: the projects table here is a lazy mirror, and a
-- link's key is kept from the project's first save, before a workflow mirrors it.
--
-- Conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits, no triggers.
CREATE TABLE project_secret (
    project_id  TEXT NOT NULL,
    -- What it is for: 'gtfs_link/<feed_id>'.
    name        TEXT NOT NULL,
    -- The ring key it is sealed under; a start with a new first key re-seals.
    key_version TEXT NOT NULL,
    -- The 12-byte nonce, then the ciphertext and its tag.
    ciphertext  BLOB NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (project_id, name)
) STRICT;
