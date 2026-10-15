-- 0016 — remove the Transitland API key from stored loader parameters.
--
-- The resolver used to put the deployment's Transitland key into the GTFS
-- loader's params, and the runner stored those params verbatim in
-- ingestion_run.parameters_json. The loader no longer stores it
-- (`_SECRET_PARAMS` in loaders/_ingestion.py); this clears the copies already
-- written. A merge patch with null removes the key and leaves the rest as is.
UPDATE catalog.ingestion_run
SET parameters_json = json_merge_patch(parameters_json, '{"transitland_api_key": null}')
WHERE json_extract(parameters_json, '$.transitland_api_key') IS NOT NULL;
