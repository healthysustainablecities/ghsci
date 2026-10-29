ALTER TABLE @catalog@.loader_output_manifest
    ADD COLUMN manifest_version integer NOT NULL DEFAULT 1;
ALTER TABLE @catalog@.loader_output_manifest
    ADD COLUMN required_artifacts_json jsonb NOT NULL DEFAULT '[]'::jsonb;
