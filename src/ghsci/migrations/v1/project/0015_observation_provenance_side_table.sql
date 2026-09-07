-- 0015 — provenance out of the hot observation row.
--
-- The Postgres half of this change is `storage_postgres/migrations/0010`, and
-- the two are deliberately one change in two dialects: the schema-parity tests
-- require every table and column to exist in both editions, with `project_id`
-- the single documented exception (a Postgres file holds every project, a
-- DuckDB file holds one — ADR 0008 D1). So this table has no `project_id`.
--
-- Why, measured on the live Postgres deployment where real data lives: an
-- `observation` row is 516 B of which `lineage_json` is 330 B — 64% — and the
-- serving path reads values, never provenance. Scanning the real 198,589-row
-- table costs 13,227 heap pages with the JSON inline and 4,672 without, for
-- identical results (69 ms → 45 ms warm). The DuckDB edition stores the same
-- rows and pays the same tax.
--
-- The JSON cannot be deduplicated: 196,827 distinct values across 198,589 rows.
-- Relocation is the only move.
--
-- Only non-empty provenance is stored. `{}` is the port's default for a missing
-- row, so an absent satellite and an empty object are the same value to every
-- reader — which keeps this table empty on the paths that never set lineage.

CREATE TABLE curated.observation_lineage (
    observation_id  UUID NOT NULL PRIMARY KEY,
    lineage_json    JSON NOT NULL
);

INSERT INTO curated.observation_lineage (observation_id, lineage_json)
SELECT id, lineage_json
FROM curated.observation
WHERE lineage_json IS NOT NULL AND CAST(lineage_json AS VARCHAR) <> '{}';

ALTER TABLE curated.observation DROP COLUMN lineage_json;
