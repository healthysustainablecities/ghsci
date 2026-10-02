-- 0016: at most one current grid cell per logical cell in a project.
--
-- A grid cell has two identities. Its row id names one temporal version: when
-- the cell's content changes the old row is retired and a new id is issued, so
-- history, provenance, scenarios and foreign keys keep the version they meant.
-- Its `cell_key` ("<grid_id>:<row>:<col>", where grid_id digests the lattice's
-- CRS, cell size and origin) names the logical cell, and is the key to join on
-- across runs and vintages.
--
-- `ux_feature_current_identity` already makes a key unique within one source,
-- because the record ref encodes the same lattice, row and column. It does not
-- stop two sources from each keeping a current copy of the same lattice, which
-- would count the same people twice in every aggregate. This index does.
-- Production had 512,544 current cells and no duplicate key when it was added.
CREATE UNIQUE INDEX ux_feature_current_cell_key
    ON @curated@.feature (project_id, (attributes_json ->> 'cell_key'))
    WITH (fillfactor = 100)
    WHERE is_current AND type_slug = 'grid_cell' AND attributes_json ? 'cell_key';
