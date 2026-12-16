-- migration-lint: destructive delete-rows -- values on the grid become raster files (ADR 0028) and existing projects are run again, as the owner accepted.
--
-- 0020 — the records of the grid and of its input layers. The values are in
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
