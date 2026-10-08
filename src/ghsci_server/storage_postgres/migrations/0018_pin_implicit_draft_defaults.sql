-- 0018 — keep drafts on the method and grid they already resolve to.
--
-- Ported from src/ghsci/migrations/v1/global/0003_pin_implicit_draft_defaults.sql,
-- which states the reason: ProjectConfig's defaults moved to legacy GHSCI 4.16
-- (`methodology`, `aggregation`), and a stored draft without one of those keys
-- would otherwise follow the new default on its next run. This writes down the
-- value each such draft has always resolved to.
--
-- Same selection as the DuckDB file: `->` and `#>` return SQL NULL only for an
-- absent key, so a key that is present, even null, is left alone, and so is a
-- draft with the pre-`aggregation` grid keys under `population`.
UPDATE @global@.projects
SET draft_config_json = draft_config_json || '{"methodology": "legacy_v0"}'::jsonb
WHERE jsonb_typeof(draft_config_json) = 'object'
  AND draft_config_json -> 'methodology' IS NULL;

UPDATE @global@.projects
SET draft_config_json = draft_config_json
    || '{"aggregation": {"method": "canonical"}}'::jsonb
WHERE jsonb_typeof(draft_config_json) = 'object'
  AND draft_config_json -> 'aggregation' IS NULL
  AND draft_config_json #> '{population,grid_method}' IS NULL
  AND draft_config_json #> '{population,grid_size_m}' IS NULL
  AND draft_config_json #> '{population,grid_crs}' IS NULL
  AND draft_config_json #> '{population,active_grid_name}' IS NULL;
