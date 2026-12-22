-- Input files a published record names are kept, as a current pin's are.
--
-- An update moves the pins before the run that needs them succeeds. When that run
-- fails, or indicators are not computed again, the results on show still come from
-- the earlier files, which no pin names any more. The record of their data
-- preparation does (phase_outputs.artifact_manifest_json, $.provenance), so its
-- content hashes count too: for the current data preparation, and for the one the
-- current indicators were computed from. Records of older runs hold nothing.
DROP VIEW cache_retained_artifacts;

CREATE VIEW cache_retained_artifacts AS
WITH prepared(output_id) AS (
    SELECT current_output_id
    FROM project_phase_state
    WHERE phase_key = 'data_preparation'
    UNION
    SELECT upstream.value
    FROM project_phase_state s
    JOIN phase_outputs o ON o.id = s.current_output_id
    JOIN json_each(o.upstream_output_ids_json) upstream
    WHERE s.phase_key = 'indicator_computation'
),
named(content_sha256) AS (
    SELECT content_sha256 FROM cache_project_sources
    UNION
    SELECT json_extract(source.value, '$.content_sha256')
    FROM prepared
    JOIN phase_outputs o ON o.id = prepared.output_id
    JOIN json_each(o.artifact_manifest_json, '$.provenance.inputs') input
    JOIN json_each(input.value, '$.sources') source
)
SELECT DISTINCT
    a.artifact_key,
    a.artifact_kind,
    g.generation_id,
    g.landing_path,
    m.member_name,
    m.content_sha256
FROM cache_artifacts a
JOIN cache_artifact_generations g ON g.generation_id = a.active_generation_id
JOIN cache_artifact_members m ON m.generation_id = g.generation_id
JOIN named n ON n.content_sha256 = m.content_sha256;
