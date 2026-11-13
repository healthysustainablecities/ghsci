-- 0025 — keep drafts on the method and grid they already resolve to.
--
-- Ported from src/ghsci/migrations/v1/global/0004_pin_legacy_defaults.sql,
-- which states the reason: ProjectConfig's defaults moved back to the GHSCI
-- method on the canonical grid (ADR 0021), and a stored draft without
-- `methodology` or `aggregation` would otherwise follow the new default on its
-- next run. This writes down the value each such draft has resolved to since
-- 0018: legacy_v4_16 on legacy GHSCI's grid.
--
-- Same selection as the DuckDB file: `->` and `#>` return SQL NULL only for an
-- absent key, so a key that is present, even null, is left alone, and so is a
-- draft with the pre-`aggregation` grid keys under `population`.
UPDATE @global@.projects
SET draft_config_json = draft_config_json || '{"methodology": "legacy_v4_16"}'::jsonb
WHERE jsonb_typeof(draft_config_json) = 'object'
  AND draft_config_json -> 'methodology' IS NULL;

UPDATE @global@.projects
SET draft_config_json = draft_config_json
    || '{"aggregation": {"method": "legacy_grid"}}'::jsonb
WHERE jsonb_typeof(draft_config_json) = 'object'
  AND draft_config_json -> 'aggregation' IS NULL
  AND draft_config_json #> '{population,grid_method}' IS NULL
  AND draft_config_json #> '{population,grid_size_m}' IS NULL
  AND draft_config_json #> '{population,grid_crs}' IS NULL
  AND draft_config_json #> '{population,active_grid_name}' IS NULL;
