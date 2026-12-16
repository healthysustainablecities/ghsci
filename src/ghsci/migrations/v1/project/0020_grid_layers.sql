-- migration-lint: destructive delete-rows -- values on the grid become raster files (ADR 0028) and existing projects are run again, as the owner accepted.
--
-- 0020 — the records of the grid, of its input layers and of its results. The values are in
-- `artifacts/{project}/grid/{digest}.tif`; these rows say which file is current.

-- One row: the lattice the squares' `row` and `col` count in, and the digest of
-- the lattice and the squares. No key, as nothing writes a second row.
CREATE TABLE curated.grid (
    crs             TEXT NOT NULL,
    transform_json  JSON NOT NULL,
    grid_digest     TEXT NOT NULL
);

-- `source_id` and `ingestion_run_id` are references DuckDB cannot enforce
-- across schemas, as on `curated.observation`.
CREATE TABLE curated.grid_input (
    attribute_key     TEXT      NOT NULL PRIMARY KEY,
    digest            TEXT      NOT NULL,
    grid_digest       TEXT      NOT NULL,
    unit              TEXT,
    lineage_json      JSON      NOT NULL,
    source_id         UUID      NOT NULL,
    ingestion_run_id  UUID      NOT NULL,
    updated_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

DELETE FROM curated.observation_lineage WHERE observation_id IN (
    SELECT o.id FROM curated.observation o
    JOIN curated.feature f ON f.id = o.feature_id
    WHERE f.type_slug = 'grid_cell'
);
DELETE FROM curated.observation WHERE feature_id IN (
    SELECT id FROM curated.feature WHERE type_slug = 'grid_cell'
);
-- A square's copy of its population.
UPDATE curated.feature
SET attributes_json = json_merge_patch(attributes_json, '{"population_total": null}')
WHERE type_slug = 'grid_cell'
  AND json_exists(attributes_json, '$.population_total');

-- With its manifest a step would be judged current with no layer stored.
DELETE FROM catalog.loader_output_manifest;

-- A result on the grid is a layer too, and its set names the file. Every stored result
-- goes: nearly all are made from the grid's, and a publication is whole or not at all.
DELETE FROM curated.indicator_result_publication;
DELETE FROM curated.indicator_result_generation_member;
DELETE FROM curated.indicator_result_generation;
DELETE FROM curated.indicator_result;
DELETE FROM curated.indicator_result_set;

-- Both set for a succeeded set on the grid that stored values, else neither.
ALTER TABLE curated.indicator_result_set ADD COLUMN grid_layer_digest TEXT;
ALTER TABLE curated.indicator_result_set ADD COLUMN grid_digest TEXT;

-- 0014's view again: its `*` was read when it was made.
CREATE OR REPLACE VIEW serving.indicator_result_set_v AS
SELECT result.*
FROM curated.indicator_result_publication publication
JOIN curated.indicator_result_generation_member member
  ON member.generation_id = publication.generation_id
JOIN curated.indicator_result_set result
  ON result.id = member.result_set_id
WHERE result.status = 'succeeded';
