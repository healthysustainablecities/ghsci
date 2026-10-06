-- 0017 — pin the analysis grid of drafts that never chose one.
--
-- Ported from src/ghsci/migrations/v1/global/0002_pin_implicit_draft_aggregation.sql,
-- which states the reason: ProjectConfig's default analysis grid moved from the
-- metric fishnet to the canonical lattice, and a stored draft without an
-- `aggregation` section would otherwise follow it on its next run. This writes
-- down the fishnet those drafts have always run on.
--
-- Same selection as the DuckDB file: `->` and `#>` return SQL NULL only for an
-- absent key, so a draft with `aggregation: null` or with the pre-`aggregation`
-- grid keys under `population` (moved by ghsci/settings/draft.py at read) is
-- left alone.
UPDATE @global@.projects
SET draft_config_json = draft_config_json
    || '{"aggregation": {"method": "metric_regular"}}'::jsonb
WHERE jsonb_typeof(draft_config_json) = 'object'
  AND draft_config_json -> 'aggregation' IS NULL
  AND draft_config_json #> '{population,grid_method}' IS NULL
  AND draft_config_json #> '{population,grid_size_m}' IS NULL
  AND draft_config_json #> '{population,grid_crs}' IS NULL
  AND draft_config_json #> '{population,active_grid_name}' IS NULL;
