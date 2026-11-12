-- 0004 — keep drafts on the method and grid they already resolve to.
--
-- ProjectConfig's defaults moved back to the GHSCI method on the canonical grid
-- (ADR 0021): `methodology` from legacy_v4_16 to legacy_v0, and `aggregation`
-- from legacy GHSCI's 100 m grid (`legacy_grid`) to the canonical lattice.
-- Drafts are stored as the client wrote them, so a draft that never set one of
-- these would follow the new default on its next run and its results would
-- change. Each statement writes down the value such a draft has always resolved
-- to (since 0003), and touches only drafts without that key. New projects get
-- the new defaults.
--
-- Left alone, as in 0002 and 0003: a key that is present (even null), and, for
-- the grid, a draft still holding the pre-`aggregation` grid keys under
-- `population` (ghsci/settings/draft.py moves those at read).
UPDATE projects
SET draft_config_json = json_merge_patch(draft_config_json, '{"methodology": "legacy_v4_16"}')
WHERE json_type(draft_config_json) = 'OBJECT'
  AND json_extract(draft_config_json, '$.methodology') IS NULL;

UPDATE projects
SET draft_config_json = json_merge_patch(
    draft_config_json, '{"aggregation": {"method": "legacy_grid"}}'
)
WHERE json_type(draft_config_json) = 'OBJECT'
  AND json_extract(draft_config_json, '$.aggregation') IS NULL
  AND json_extract(draft_config_json, '$.population.grid_method') IS NULL
  AND json_extract(draft_config_json, '$.population.grid_size_m') IS NULL
  AND json_extract(draft_config_json, '$.population.grid_crs') IS NULL
  AND json_extract(draft_config_json, '$.population.active_grid_name') IS NULL;
