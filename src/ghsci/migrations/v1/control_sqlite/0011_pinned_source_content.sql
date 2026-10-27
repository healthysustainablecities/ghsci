-- A project's source pin also names the bytes it was prepared from.
--
-- The pin's identity_sha256 names the upstream snapshot (an OSM extract id and
-- its validator), not its bytes. Once the cache's LRU budget has evicted that
-- extract, a rerun could only download the provider's current file, which is
-- a newer extract under the same URL, and fail. With the raw SHA-256 on the pin
-- the loader finds the clipped PBF it cut from those bytes and reruns from it.
-- NULL on pins written before this column, and on pins whose bytes are not
-- known yet; the next successful run of the project fills it.
ALTER TABLE cache_project_sources ADD COLUMN content_sha256 TEXT;

-- The cached payloads a project pin still names: the extracts an off-host
-- archive must keep. Derived from the pins rather than stored as a flag, so it
-- cannot disagree with them when a project moves to a newer extract or is
-- deleted. Only payloads still in the cache are listed (an evicted artifact has
-- no row); cache_project_sources.content_sha256 is the durable list of the
-- bytes a pin needs, whether or not they are still here.
CREATE VIEW cache_retained_artifacts AS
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
JOIN cache_project_sources p ON p.content_sha256 = m.content_sha256;
