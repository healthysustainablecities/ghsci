-- 0007 — make (project_id, config_version) unique.
--
-- `create_snapshot` allocates COALESCE(MAX(config_version), 0) + 1. Two
-- concurrent snapshots with DIFFERENT hashes could read the same MAX and
-- both insert it: nothing constrained the version, only the hash. The
-- adapter now serialises writers with a row lock on `projects`; this index
-- is the arbiter that makes the database, not the code, the final word.
--
-- Existing duplicates (corrupt history, expected none) are renumbered
-- deterministically first, rather than failing the boot: per (project_id,
-- config_version) group the EARLIEST row (created_at, then id) keeps its
-- number, and each later twin moves to a fresh number past the project's
-- current MAX — history stays dense for the survivors and totally ordered
-- for the moved rows.
WITH ranked AS (
    SELECT
        id,
        project_id,
        row_number() OVER (
            PARTITION BY project_id, config_version
            ORDER BY created_at, id
        ) - 1 AS dup_rank
    FROM @global@.project_config_snapshot
),
mx AS (
    SELECT project_id, max(config_version) AS max_v
    FROM @global@.project_config_snapshot
    GROUP BY project_id
),
bumps AS (
    SELECT
        r.id,
        m.max_v + row_number() OVER (
            PARTITION BY r.project_id ORDER BY r.id
        ) AS new_v
    FROM ranked r
    JOIN mx m USING (project_id)
    WHERE r.dup_rank > 0
)
UPDATE @global@.project_config_snapshot s
SET config_version = b.new_v
FROM bumps b
WHERE s.id = b.id;

CREATE UNIQUE INDEX ux_project_config_snapshot_version
    ON @global@.project_config_snapshot (project_id, config_version);
