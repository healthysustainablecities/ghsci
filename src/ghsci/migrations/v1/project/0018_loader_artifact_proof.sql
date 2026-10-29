-- Existing manifests have no proof of required derived files and rebuild once.
ALTER TABLE catalog.loader_output_manifest
    ADD COLUMN manifest_version INTEGER DEFAULT 1;
ALTER TABLE catalog.loader_output_manifest
    ADD COLUMN required_artifacts_json VARCHAR DEFAULT '[]';
