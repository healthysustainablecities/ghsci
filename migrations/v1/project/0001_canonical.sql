-- Per-project DB schema — base tier.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md:
--   * catalog.dataset_preset (Layer A reference)
--   * catalog.data_source (per-project source registry)
--   * curated.feature_type (feature class registry)
--
-- Forward-only, additive, idempotent. Schema-qualified names.
-- The migration runner ensures the spatial extension is loaded.

CREATE TABLE IF NOT EXISTS _migration (
    id          TEXT     PRIMARY KEY,
    applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    checksum    TEXT     NOT NULL
);

CREATE SCHEMA IF NOT EXISTS catalog;
CREATE SCHEMA IF NOT EXISTS curated;
CREATE SCHEMA IF NOT EXISTS serving;

-- ---- catalog.dataset_preset ---------------------------------------
-- Layer A reference catalog of bundled dataset presets (per
-- 04_CONFIGURATION_MANAGEMENT.md). Replicated to each per-project DB
-- at project creation; read-only at runtime. The in-process
-- ``ghsci.catalog.PresetRegistry`` is the source of truth in v1.
CREATE TABLE IF NOT EXISTS catalog.dataset_preset (
    id                       TEXT     PRIMARY KEY,  -- snake_case slug
    loader                   TEXT     NOT NULL,
    default_params_json      JSON     NOT NULL DEFAULT '{}',
    metadata_json            JSON     NOT NULL DEFAULT '{}',
    display_order            INTEGER  NOT NULL DEFAULT 0,
    available_from           DATE,
    available_to             DATE
);

-- ---- catalog.data_source ------------------------------------------
-- Per-project registered sources with structured citation /
-- attribution / coverage / provenance metadata that reports read
-- directly. Three orthogonal column groups per the architecture's
-- "three orthogonal concerns" split.
CREATE TABLE IF NOT EXISTS catalog.data_source (
    id                          UUID     PRIMARY KEY,
    -- Identity (NOT NULL).
    slot_name                   TEXT     NOT NULL,
    provider                    TEXT     NOT NULL,
    storage_type                TEXT     NOT NULL,
    integration_role            TEXT     NOT NULL,
    loader                      TEXT     NOT NULL,
    preset_id                   TEXT,    -- FK-style by slug to catalog.dataset_preset.id
    -- Citation block (NOT NULL after first apply).
    title                       TEXT     NOT NULL,
    short_name                  TEXT,
    citations_json              JSON     NOT NULL DEFAULT '[]',
    attribution                 TEXT     NOT NULL,
    license                     TEXT     NOT NULL,
    methodology_url             TEXT,
    -- Coverage.
    coverage_temporal_from      DATE,
    coverage_temporal_to        DATE,
    coverage_spatial            TEXT,
    -- Provenance (filled by loader at first apply).
    upstream_version            TEXT,
    last_known_upstream_version TEXT,
    retrieved_at                TIMESTAMP,
    source_url                  TEXT,
    storage_uri                 TEXT,
    expected_update_frequency   TEXT,
    -- Free-form (display-only per JSON-column policy).
    notes_json                  JSON     NOT NULL DEFAULT '{}',
    created_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (storage_type IN ('raster', 'vector', 'tabular', 'network', 'gtfs')),
    CHECK (integration_role IN (
        'population', 'osm', 'gtfs', 'urban_region', 'reference_benchmark', 'custom'
    )),
    CHECK (
        expected_update_frequency IS NULL
        OR expected_update_frequency IN (
            'continuous', 'daily', 'weekly', 'monthly', 'annual', 'irregular', 'static'
        )
    )
);

-- Uniqueness is (slot_name, upstream_version) per
-- 06_CANONICAL_DATA_MODEL.md. Multi-instance loaders (gtfs.0, gtfs.1)
-- get distinct slot_name values so two feeds at the same upstream
-- version do not collide.
CREATE UNIQUE INDEX IF NOT EXISTS ux_data_source_slot_version
    ON catalog.data_source (slot_name, upstream_version);

-- ---- curated.feature_type -----------------------------------------
CREATE TABLE IF NOT EXISTS curated.feature_type (
    id                  UUID     PRIMARY KEY,
    type_slug           TEXT     NOT NULL UNIQUE,
    name                TEXT     NOT NULL,
    geometry_family     TEXT     NOT NULL,
    description         TEXT,
    parent_type_slug    TEXT,    -- advisory; references curated.feature_type.type_slug
    metadata_json       JSON     NOT NULL DEFAULT '{}',
    CHECK (geometry_family IN (
        'point', 'linestring', 'polygon', 'multi', 'raster', 'graph'
    ))
);
