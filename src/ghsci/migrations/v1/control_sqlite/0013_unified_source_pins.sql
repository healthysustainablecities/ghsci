-- One pin per source part, for any provider, with the resolved source kept.
--
-- source_part is '' for a loader with one source and the feed id for each
-- timetable, so one vanished feed blocks only itself. resolved_json is the
-- pinned ResolvedSource a rerun is handed back. The foreign key to
-- cache_sources is dropped: STAC, Earth Engine, timetable and local sources
-- never write that table, and a pin must not depend on it. SQLite drops a
-- foreign key only by rebuilding the table; the view reading it goes first.
-- OSM pins written before this get resolved_json from Python on open
-- (backfill_osm_pins), and only when their cache_sources row still names them.
--
-- migration-lint: destructive drop-table, rename -- the rebuild that drops the
--     foreign key. A release before this one upserts pins ON CONFLICT
--     (project_id, loader_role), which the new key no longer matches, so a
--     rollback past it cannot pin OSM: the deploy holds for approval.
DROP VIEW cache_retained_artifacts;

CREATE TABLE cache_project_sources_new (
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    loader_role     TEXT NOT NULL,
    source_part     TEXT NOT NULL DEFAULT '',
    provider        TEXT NOT NULL,
    source_key      TEXT NOT NULL,
    identity_sha256 TEXT NOT NULL,
    selected_at     TEXT NOT NULL,
    content_sha256  TEXT,
    resolved_json   TEXT,
    PRIMARY KEY (project_id, loader_role, source_part)
) STRICT;

INSERT INTO cache_project_sources_new
    (project_id, loader_role, provider, source_key, identity_sha256,
     selected_at, content_sha256)
SELECT project_id, loader_role, provider, source_key, identity_sha256,
       selected_at, content_sha256
FROM cache_project_sources;

DROP TABLE cache_project_sources;

ALTER TABLE cache_project_sources_new RENAME TO cache_project_sources;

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
