-- 0002 — pin the analysis grid of drafts that never chose one.
--
-- A draft without an `aggregation` section resolves to ProjectConfig's default.
-- That default was the metric fishnet (`metric_regular`) and is now the
-- canonical lattice (Standard grid). Drafts are stored as the client wrote
-- them, so without this a project that never chose a grid would move to the
-- new default on its next run and its results would change. This writes down
-- the grid those drafts have always run on. New web projects have stored an
-- explicit `aggregation` since #350, so they are not touched.
--
-- Also left alone: a draft that already has `aggregation` (even null), and a
-- draft still holding the pre-`aggregation` grid keys under `population`. The
-- draft read boundary (ghsci/settings/draft.py) moves those keys itself, and
-- a section written here would take precedence over them.
UPDATE projects
SET draft_config_json = json_merge_patch(
    draft_config_json, '{"aggregation": {"method": "metric_regular"}}'
)
WHERE json_type(draft_config_json) = 'OBJECT'
  AND json_extract(draft_config_json, '$.aggregation') IS NULL
  AND json_extract(draft_config_json, '$.population.grid_method') IS NULL
  AND json_extract(draft_config_json, '$.population.grid_size_m') IS NULL
  AND json_extract(draft_config_json, '$.population.grid_crs') IS NULL
  AND json_extract(draft_config_json, '$.population.active_grid_name') IS NULL;
