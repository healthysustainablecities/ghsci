-- ---- Materialized Explore-map layers manifest ------------------
--
-- A serving-tier cache of the Explore layers manifest (layer list +
-- per-layer style + choropleth class breaks + build version), keyed
-- by ``(project_id, version)`` where ``version`` is the build's
-- ``config_hash`` (the apply snapshot's hash).
--
-- WHY: ``GET …/layers`` previously had to OPEN the per-project DuckDB
-- to count features + compute choropleth breaks on every request. That
-- read is blocked whenever ANY run (apply OR indicator/report) holds
-- the per-project single-writer lock — so an indicator compute made
-- the manifest unreadable, and the endpoint mis-reported the project
-- as "building". The manifest is small, deterministic per build, and
-- changes only on apply, so it is materialized here in the GLOBAL DB
-- and served without touching the locked per-project DB. See
-- docs/architecture/18_FRONTEND_ARCHITECTURE.md (Explore manifest) +
-- the manifest read path in ``api/routes/layers.py``.
--
-- INVALIDATION is automatic: a new apply freezes a new snapshot → new
-- ``config_hash`` → the read path sees ``version != built_hash``,
-- rebuilds on demand (the per-project DB is free post-apply), and
-- backfills a fresh row. Older versions are retained (audit/replay);
-- the read path always selects the row matching the current build.
--
-- Forward-only + idempotent (CREATE TABLE / INDEX IF NOT EXISTS).

CREATE TABLE IF NOT EXISTS project_layers_manifest (
    project_id     UUID       NOT NULL,
    version        TEXT       NOT NULL,
    -- The full JSON-serialized ``LayersManifestResponse`` as built at
    -- apply time. The run-state fields (``data_state`` / ``last_run`` /
    -- ``pipeline_running`` / ``compute_running``) are recomputed fresh
    -- by the read path on every request and overwrite whatever is here.
    manifest_json  JSON       NOT NULL,
    built_at       TIMESTAMP  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (project_id, version)
);

CREATE INDEX IF NOT EXISTS ix_project_layers_manifest_built
    ON project_layers_manifest (project_id, built_at DESC);
