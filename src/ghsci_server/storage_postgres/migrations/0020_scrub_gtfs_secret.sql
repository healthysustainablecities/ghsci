-- 0019 — remove the Transitland API key from stored loader parameters.
--
-- Ported from src/ghsci/migrations/v1/project/0017_scrub_gtfs_secret.sql,
-- which states the reason: the key used to reach ingestion_run.parameters_json
-- through the GTFS loader's params.
UPDATE @catalog@.ingestion_run
SET parameters_json = parameters_json - 'transitland_api_key'
WHERE parameters_json ? 'transitland_api_key';
