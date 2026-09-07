-- 0010 — provenance out of the hot heap.
--
-- Measured on the live deployment (2026-09-07): an `observation` row is 516 B of
-- which `lineage_json` is 330 B — 64% — and an `indicator_result` row is 247 B of
-- which it is 103 B. The serving path reads values, not provenance, so every
-- value scan drags that JSON through the buffer pool. On the real 198,589-row
-- table: 13,227 heap pages with it, 4,672 without, for identical results.
--
-- It cannot be normalised away. Cardinality is 196,827 distinct values across
-- 198,589 rows — the provenance is genuinely per-row, not repeated metadata. It
-- can only be relocated, which is what this migration does.
--
-- `toast_tuple_target = 128` was tried first and measured to do nothing:
-- PostgreSQL declines to push a 330 B attribute out of line whatever the
-- reloption says, even with STORAGE EXTERNAL. Verified twice on copies of the
-- real rows before falling back to this structural split.
--
-- Semantics are unchanged. Every row that had lineage still has it, addressed by
-- primary key; the readers that want provenance join one table, and the value
-- readers — `list_current_values`, `digest_current_values`, and every
-- `@serving@` view, none of which ever selected `lineage_json` — simply get a
-- narrower heap.
--
-- NOTE ON SPACE: `DROP COLUMN` only marks the attribute dropped. Existing heap
-- pages keep their bytes until the table is rewritten (`VACUUM FULL` / `CLUSTER`,
-- both exclusive-lock operations, and `pg_repack` is not installed on the
-- deployment cluster). New and re-applied projects are narrow immediately; an
-- existing table needs an operator rewrite in a maintenance window to reclaim.

-- [D1] `project_id` is carried so this table can be pruned, and later
-- partitioned, alongside its parent — but it deliberately does NOT get its own
-- foreign key to `projects`. The parent row already enforces that reference, and
-- a satellite written once per observation would otherwise double the per-row FK
-- verification against a 3-row table that already absorbs 13.9 M sequential
-- scans during a bulk load.
CREATE TABLE @curated@.observation_lineage (
    observation_id  UUID  NOT NULL PRIMARY KEY
                          REFERENCES @curated@.observation(id) ON DELETE CASCADE,
    project_id      UUID  NOT NULL,
    lineage_json    JSONB NOT NULL
);

CREATE INDEX ix_observation_lineage_project
    ON @curated@.observation_lineage (project_id);

-- The satellite holds tenant data, so it takes the same fail-closed policy 0006
-- applies to every project-scoped table. Omitting it would leave provenance
-- readable across tenants the moment a deployment moves to the app role — the
-- exact hole the policy loop exists to close.
ALTER TABLE @curated@.observation_lineage ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @curated@.observation_lineage FOR ALL
    USING (project_id IN (SELECT id FROM @global@.projects))
    WITH CHECK (project_id IN (SELECT id FROM @global@.projects));

-- Only non-empty provenance is carried across: `{}` is the port's default for a
-- missing row, so an absent satellite and an empty object are the same value to
-- every reader. This keeps the satellite small on the paths that never set it.
INSERT INTO @curated@.observation_lineage (observation_id, project_id, lineage_json)
SELECT id, project_id, lineage_json
FROM @curated@.observation
WHERE lineage_json IS NOT NULL AND lineage_json <> '{}'::jsonb;

ALTER TABLE @curated@.observation DROP COLUMN lineage_json;

-- WHY `indicator_result` IS NOT IN THIS MIGRATION, despite carrying 103 B of the
-- same JSON in a 247 B row. The two tables look alike and are not:
--
--   * `observation.lineage_json` is unique per row — 196,827 distinct values in
--     198,589 rows — so relocation is the only available move, and this is it.
--   * `indicator_result.lineage_json` is written per BATCH, one scalar value
--     shared by every row the batch inserts (`_write_batch`), which is why its
--     cardinality is 453,605 over 1,382,790 rows. It is redundant, not unique.
--
-- Relocating it row-by-row would also force `_write_batch` to materialise the
-- generated ids it deliberately avoids building — the comment there is explicit
-- that server-side `gen_random_uuid()` beats a city-sized uuid list in Python.
-- The right shape for that table is a deduplicating lineage dimension keyed by
-- content hash, which the batch path can write as one scalar per batch. That is
-- a separate migration with its own measurement, not a variation of this one.
--
-- Autovacuum on the satellite is left at defaults deliberately: it is written
-- once per parent row and read rarely, so the aggressive scale factors the large
-- fact tables want would only add wakeups here.
