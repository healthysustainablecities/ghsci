-- Project-tier schema, Postgres edition.
--
-- Ported from src/ghsci/migrations/v1/project/*.sql (twelve files, 898 lines).
-- The DuckDB baseline is the source of truth for WHAT this schema means; this is
-- the same meaning expressed in Postgres, which is frequently not the same text.
-- Markers, as in 0001_orchestration.sql:
--
--   [TYPE]     a type Postgres does better (JSONB, TIMESTAMPTZ, ENUM, geometry)
--   [UNMIRROR] a DuckDB workaround this file must NOT copy (ADR 0007 invariant 4)
--   [PG]       something Postgres needs that DuckDB gave free, or offers that
--              DuckDB has no form of
--   [SAME]     kept although Postgres offers an alternative, because the
--              alternative would change behaviour (invariant 1)
--   [D1]       a consequence of ADR 0008 D1 — see immediately below
--
-- ====================================================================
-- [D1] THE SHAPE CHANGE. Read this before anything else in the file.
-- ====================================================================
--
-- The DuckDB edition gives every project its own database file, so its
-- project-tier tables need no tenant column: the file IS the tenant. ADR 0008 D1
-- decided the Postgres edition does NOT mirror that — one shared schema keyed by
-- `project_id`, never a database or a schema per project — because a per-project
-- schema puts multi-tenancy behind a migration across every project's data and
-- leaves row-level security nothing to attach to. D1 is called out there as the
-- only genuinely one-way decision in that ADR.
--
-- So almost every table below carries `project_id UUID NOT NULL REFERENCES
-- projects(id)`, and every uniqueness rule the baseline states gains it as a
-- leading column. A rule that reads "scenario name is project-unique" was already
-- per-project in the baseline by construction; here it has to say so.
--
-- The exception, and the rule for applying it: five tables hold NO project data.
-- `catalog.dataset_preset`, `curated.indicator_definition`, `.indicator_input`,
-- `.indicator_dependency` and `curated.report_definition` are synced from the
-- in-process Python registries and are byte-identical for every project running
-- the same code. The baseline replicates them into each project file because an
-- embedded database has no other option. Shared here, keyed by their natural
-- slug, so that every foreign key onto them stays single-column.
--
-- `curated.feature_type` is deliberately NOT in that set even though it looks
-- similar. Its rows are minted by loaders with per-project ids, not derived from
-- code, so two projects registering 'sample_point' would collide on the
-- baseline's `type_slug UNIQUE`. It is per-project, unique on (project_id, slug).
--
-- Unqualified `projects` resolves through the adapter's `search_path`, exactly as
-- in 0001_orchestration.sql. The three sub-schemas are explicit because the whole
-- adapter's SQL names them.

CREATE SCHEMA IF NOT EXISTS @catalog@;
CREATE SCHEMA IF NOT EXISTS @curated@;
CREATE SCHEMA IF NOT EXISTS @serving@;

-- ---- Vocabularies -------------------------------------------------
--
-- [TYPE] Native ENUM for every CHECK (... IN ...) vocabulary, on the same
-- reasoning as the global tier: DuckDB's ENUM cannot be extended without
-- rewriting the column, Postgres's can (`ALTER TYPE ... ADD VALUE` is
-- catalog-only). It matters more here than there. `curated.observation` and
-- `curated.indicator_result` are the two tables that grow with city size, and
-- each carries two of these columns — 4 bytes instead of a varlena, on millions
-- of rows, in tables that are also bulk-loaded.
--
-- Declaration order is lifecycle order wherever the vocabulary has one, because
-- an enum compares by declaration order.

CREATE TYPE source_storage_type AS ENUM ('raster', 'vector', 'tabular', 'network', 'gtfs');

CREATE TYPE source_integration_role AS ENUM (
    'population', 'osm', 'gtfs', 'region', 'reference_benchmark', 'custom'
);

CREATE TYPE source_update_frequency AS ENUM (
    'continuous', 'daily', 'weekly', 'monthly', 'annual', 'irregular', 'static'
);

CREATE TYPE geometry_family AS ENUM (
    'point', 'linestring', 'polygon', 'multi', 'raster', 'graph'
);

CREATE TYPE value_type AS ENUM (
    'numeric', 'integer', 'boolean', 'text', 'categorical', 'object', 'array'
);

CREATE TYPE quality_flag AS ENUM (
    'null', 'ok', 'low_coverage', 'imputed', 'interpolated', 'suspect'
);

CREATE TYPE ingestion_status AS ENUM ('running', 'succeeded', 'failed', 'cancelled');

CREATE TYPE quarantine_record_kind AS ENUM (
    'feature', 'observation', 'asset', 'tabular_row'
);

CREATE TYPE quarantine_error_code AS ENUM (
    'geometry_invalid',
    'geometry_empty',
    'geometry_off_region',
    'crs_mismatch',
    'null_required_field',
    'value_out_of_range',
    'unique_violation',
    'referential_integrity_violation',
    'schema_mismatch',
    'parse_error',
    'loader_specific'
);

CREATE TYPE asset_zone AS ENUM ('raw', 'standardized', 'curated', 'serving', 'report');

CREATE TYPE relationship_kind AS ENUM (
    'spatial_containment', 'network_proximity', 'euclidean_proximity'
);

CREATE TYPE relationship_metric AS ENUM (
    'network_walking', 'network_cycling', 'euclidean'
);

CREATE TYPE scenario_delta_kind AS ENUM (
    'feature_add', 'feature_remove',
    'observation_override', 'observation_remove',
    'relationship_add', 'relationship_remove'
);

CREATE TYPE indicator_lifecycle AS ENUM ('active', 'deprecated', 'experimental');

CREATE TYPE indicator_computation_kind AS ENUM ('direct', 'derived', 'composite');

CREATE TYPE indicator_aggregation_method AS ENUM (
    'sum', 'mean', 'median', 'min', 'max', 'weighted_mean'
);

CREATE TYPE indicator_input_kind AS ENUM (
    'feature', 'feature_attribute', 'observation', 'indicator_result',
    'asset', 'parameter'
);

CREATE TYPE input_cardinality AS ENUM ('one', 'many');

CREATE TYPE result_set_status AS ENUM (
    'running', 'succeeded', 'failed', 'stale', 'cancelled'
);

CREATE TYPE indicator_result_status AS ENUM ('ok', 'stale', 'superseded');

CREATE TYPE report_output_kind AS ENUM ('pdf', 'html', 'png', 'svg', 'csv', 'json');

CREATE TYPE report_run_status AS ENUM ('running', 'succeeded', 'failed', 'cancelled');

CREATE TYPE generation_domain AS ENUM (
    'feature', 'observation', 'relationship', 'scenario'
);

-- ---- Shared registries (no project_id — see [D1] above) -----------

CREATE TABLE @catalog@.dataset_preset (
    id                       TEXT     PRIMARY KEY,  -- snake_case slug
    loader                   TEXT     NOT NULL,
    default_params_json      JSONB    NOT NULL DEFAULT '{}',
    metadata_json            JSONB    NOT NULL DEFAULT '{}',
    display_order            INTEGER  NOT NULL DEFAULT 0,
    available_from           DATE,
    available_to             DATE
);

CREATE TABLE @curated@.indicator_definition (
    slug                    TEXT     PRIMARY KEY,
    name                    TEXT     NOT NULL,
    description             TEXT,
    category                TEXT,
    version                 TEXT     NOT NULL,
    status                  indicator_lifecycle        NOT NULL,
    computation_kind        indicator_computation_kind NOT NULL,
    implementation_ref      TEXT     NOT NULL,
    result_grain            TEXT     NOT NULL,
    applies_to              JSONB    NOT NULL DEFAULT '[]',
    value_type              value_type NOT NULL,
    unit                    TEXT,
    valid_min               DOUBLE PRECISION,
    valid_max               DOUBLE PRECISION,
    aggregation_method      indicator_aggregation_method,
    parameters_json         JSONB    NOT NULL DEFAULT '{}',
    materializations_json   JSONB    NOT NULL DEFAULT '{}',
    metadata_json           JSONB    NOT NULL DEFAULT '{}',
    synced_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE @curated@.indicator_input (
    indicator_slug              TEXT NOT NULL
                                REFERENCES @curated@.indicator_definition(slug),
    input_alias                 TEXT NOT NULL,
    input_kind                  indicator_input_kind NOT NULL,
    required                    BOOLEAN NOT NULL DEFAULT true,
    feature_type_slug           TEXT,
    observation_attribute_key   TEXT,
    -- [SAME] Its own column, not a reuse of observation_attribute_key: the two
    -- name keys in different tables and one column could not say which was meant.
    feature_attribute_key       TEXT,
    dependency_indicator_slug   TEXT,
    asset_role                  TEXT,
    cardinality                 input_cardinality NOT NULL DEFAULT 'many',
    filters_json                JSONB NOT NULL DEFAULT '{}',
    metadata_json               JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (indicator_slug, input_alias)
);

CREATE TABLE @curated@.indicator_dependency (
    indicator_slug      TEXT NOT NULL REFERENCES @curated@.indicator_definition(slug),
    depends_on_slug     TEXT NOT NULL REFERENCES @curated@.indicator_definition(slug),
    dependency_role     TEXT,
    weight              DOUBLE PRECISION,
    metadata_json       JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (indicator_slug, depends_on_slug),
    CHECK (weight IS NULL OR (weight >= 0.0 AND weight <= 1.0))
);

-- [PG] The FK-side index Postgres does not create for you. `depends_on_slug` is
-- the second column of the primary key, so nothing indexes it on its own, and it
-- is both an FK and the direction the dependency graph is walked in.
CREATE INDEX ix_indicator_dependency_depends_on
    ON @curated@.indicator_dependency (depends_on_slug);

-- [PG] The catalog-sync ledger, in the migration rather than created lazily by
-- the adapter's constructor as the baseline does. Schema belongs in a migration:
-- lazily-created DDL runs on every open, needs privileges the application role
-- may not have on a managed server, and is invisible to anything that inspects
-- the schema. Shared, like the registries it guards — the manifest hash is
-- derived from code, so every project on a deployment syncs the same one.
CREATE TABLE @catalog@.indicator_catalog_sync (
    manifest_hash  TEXT PRIMARY KEY,
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE @curated@.report_definition (
    slug                    TEXT     PRIMARY KEY,
    name                    TEXT     NOT NULL,
    category                TEXT,
    output_kind             report_output_kind NOT NULL,
    languages_supported     JSONB    NOT NULL DEFAULT '[]',
    inputs_json             JSONB    NOT NULL DEFAULT '{}',
    parameters_json         JSONB    NOT NULL DEFAULT '{}',
    metadata_json           JSONB    NOT NULL DEFAULT '{}',
    synced_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ---- Per-project source registry ----------------------------------

CREATE TABLE @catalog@.data_source (
    id                          UUID NOT NULL PRIMARY KEY,
    project_id                  UUID NOT NULL REFERENCES projects(id),  -- [D1]
    slot_name                   TEXT NOT NULL,
    provider                    TEXT NOT NULL,
    storage_type                source_storage_type     NOT NULL,
    integration_role            source_integration_role NOT NULL,
    loader                      TEXT NOT NULL,
    -- [UNMIRROR] A real foreign key. The baseline calls this "FK-style by slug"
    -- and leaves it unenforced because DuckDB has no cross-schema foreign keys;
    -- catalog.dataset_preset is in another schema. Postgres has them.
    preset_id                   TEXT REFERENCES @catalog@.dataset_preset(id),
    title                       TEXT NOT NULL,
    short_name                  TEXT,
    citations_json              JSONB NOT NULL DEFAULT '[]',
    attribution                 TEXT NOT NULL,
    license                     TEXT NOT NULL,
    methodology_url             TEXT,
    coverage_temporal_from      DATE,
    coverage_temporal_to        DATE,
    coverage_spatial            TEXT,
    upstream_version            TEXT,
    last_known_upstream_version TEXT,
    retrieved_at                TIMESTAMPTZ,
    source_url                  TEXT,
    storage_uri                 TEXT,
    expected_update_frequency   source_update_frequency,
    notes_json                  JSONB NOT NULL DEFAULT '{}',
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [D1] The baseline's (slot_name, upstream_version) rule, made project-scoped.
-- [PG] NULLS NOT DISTINCT, and unlike the global tier's project-uniqueness index
-- this one wants it: `upstream_version` is NULL until a loader fills it in at
-- first apply, and two sources in one project sharing a slot name with neither
-- version yet known is the collision the rule exists to reject. The baseline gets
-- the same answer only because it never has two such rows in one file.
CREATE UNIQUE INDEX ux_data_source_slot_version
    ON @catalog@.data_source (project_id, slot_name, upstream_version)
    NULLS NOT DISTINCT;

CREATE INDEX ix_data_source_project ON @catalog@.data_source (project_id);
CREATE INDEX ix_data_source_preset ON @catalog@.data_source (preset_id);

-- ---- Feature registry ---------------------------------------------
--
-- [SAME] PostGIS is NOT created here. The baseline says "the migration runner
-- owns `_migration` and loads the spatial extension before applying this
-- baseline", and the same division holds: `CREATE EXTENSION postgis` needs
-- privileges the application role should not have, so it is the operator's
-- one-time act, not a migration's.

CREATE TABLE @curated@.feature_type (
    id                  UUID NOT NULL PRIMARY KEY,
    project_id          UUID NOT NULL REFERENCES projects(id),  -- [D1]
    type_slug           TEXT NOT NULL,
    name                TEXT NOT NULL,
    geometry_family     geometry_family NOT NULL,
    description         TEXT,
    parent_type_slug    TEXT,    -- advisory; references feature_type.type_slug
    metadata_json       JSONB NOT NULL DEFAULT '{}'
);

-- [D1] The baseline's `type_slug TEXT NOT NULL UNIQUE`, scoped. Feature types are
-- minted by loaders with per-project ids rather than derived from code, so two
-- projects both registering 'sample_point' is normal and must not collide.
CREATE UNIQUE INDEX ux_feature_type_project_slug
    ON @curated@.feature_type (project_id, type_slug);

-- ---- Ingestion lifecycle ------------------------------------------

CREATE TABLE @catalog@.ingestion_run (
    id                       UUID NOT NULL PRIMARY KEY,
    project_id               UUID NOT NULL REFERENCES projects(id),  -- [D1]
    source_id                UUID NOT NULL REFERENCES @catalog@.data_source(id),
    orchestrator             TEXT NOT NULL,
    -- [SAME] No FK. phase_run_id names a row in the SQLite control plane, which
    -- is a different store even in this edition (ADR 0008 D4 keeps identity and
    -- the workflow plane out of Postgres for now).
    phase_run_id             UUID NOT NULL,
    transformation_step      TEXT NOT NULL,
    code_version             TEXT NOT NULL,
    idempotency_key          TEXT NOT NULL,
    source_content_sha256    TEXT,
    status                   ingestion_status NOT NULL,
    started_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at             TIMESTAMPTZ,
    parameters_json          JSONB NOT NULL DEFAULT '{}',
    details_json             JSONB NOT NULL DEFAULT '{}',
    error                    TEXT,
    -- [SAME] No foreign key, deliberately, and this reverses an earlier
    -- decision in this file. Under D1 the snapshot lives in the same database,
    -- so the reference COULD be enforced — but `config_snapshot_id` is used
    -- across the codebase as an opaque LINEAGE token rather than a live
    -- reference: roughly thirty test and fixture modules mint one with
    -- `ConfigSnapshotId(uuid4())` to stand for "some config produced this", and
    -- the ports accept it without ever resolving it.
    --
    -- Enforcing it is defensible and probably right eventually. It is not a
    -- port TRANSLATION: it changes what callers must hold, for both editions,
    -- which ADR 0007 invariant 4 says to decide on its own terms rather than
    -- introduce as a side effect of expressing this schema in Postgres. The
    -- column and its index stay, so turning the constraint on later is one
    -- statement plus whatever data work it turns out to need.
    config_snapshot_id       UUID NOT NULL
);

CREATE INDEX ix_ingestion_run_source_status
    ON @catalog@.ingestion_run (source_id, status, started_at);

-- [UNMIRROR] The duplicate-run guard, in the database. The baseline says it
-- outright: "Idempotency-key uniqueness for (running, succeeded) rows is enforced
-- at the repository layer ... DuckDB v1.5 doesn't support partial unique indexes.
-- PostgreSQL gets the partial unique index."
--
-- This is not only tidier. The repository guard is a read-modify-write, and it is
-- correct exactly while one writer is in the database — which is the property
-- this edition exists to remove. Two API workers starting the same ingestion run
-- concurrently both read "no live run", and both insert. The index makes the
-- second one lose.
CREATE UNIQUE INDEX ux_ingestion_run_live_idempotency
    ON @catalog@.ingestion_run (project_id, idempotency_key)
    WHERE status IN ('running', 'succeeded');

-- [SAME] The baseline's scan index. Kept because the repository still lists runs
-- by key across all statuses, which the partial index above cannot serve.
CREATE INDEX ix_ingestion_run_idempotency
    ON @catalog@.ingestion_run (idempotency_key, status);

CREATE INDEX ix_ingestion_run_project ON @catalog@.ingestion_run (project_id);
CREATE INDEX ix_ingestion_run_config_snapshot
    ON @catalog@.ingestion_run (config_snapshot_id);

CREATE TABLE @catalog@.ingestion_quarantine (
    id                          UUID NOT NULL PRIMARY KEY,
    -- [D1] project_id even though ingestion_run_id already determines it. A
    -- row-level-security policy filters on a column of the row it is protecting;
    -- it cannot join. Every per-project table therefore carries the tenant
    -- locally, reachable-via-a-parent or not.
    project_id                  UUID NOT NULL REFERENCES projects(id),
    ingestion_run_id            UUID NOT NULL REFERENCES @catalog@.ingestion_run(id),
    record_kind                 quarantine_record_kind NOT NULL,
    target_feature_type_slug    TEXT,
    target_attribute_key        TEXT,
    payload_json                JSONB NOT NULL DEFAULT '{}',
    error_code                  quarantine_error_code NOT NULL,
    error_detail                TEXT,
    expectation_id              TEXT,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_quarantine_run_code
    ON @catalog@.ingestion_quarantine (ingestion_run_id, error_code);
CREATE INDEX ix_quarantine_project ON @catalog@.ingestion_quarantine (project_id);

-- ---- curated.feature ----------------------------------------------
--
-- [TYPE] `geometry`, PostGIS's type rather than the baseline's untyped `GEOMETRY`,
-- with the SRID carried PER VALUE — the third form this declaration has taken,
-- and the one that matches standard PostGIS practice.
--
-- `geometry(Geometry, 4326)` looked right and is wrong: `sample_point` geometry
-- is stored in the NETWORK'S METRIC CRS (see `storage/duckdb/_layer_crs.py` —
-- both the GeoJSON and MVT readers must transform FROM that CRS), so one typmod
-- SRID cannot be true for every layer in this table. SRID 0 everywhere — the
-- second form — matched the unlabeled WKB crossing the port from DuckDB, but it
-- pushed the CRS entirely into application bookkeeping and forced every spatial
-- read through `ST_SetSRID` relabeling, which no established PostGIS system
-- does. The standard resolution for a legitimately mixed-CRS column is the one
-- PostGIS is built around: each VALUE carries its true SRID, stamped by the
-- write path (which resolves the layer CRS the same way the readers do), and
-- the CHECK below refuses the unlabeled form outright. Reads then use plain
-- `ST_Transform(geometry, target)` — the same SQL pg_tileserv or Martin would
-- run — and per-layer queries stay SRID-uniform because they always filter on
-- `type_slug`.
--
-- `Geometry` rather than a concrete subtype because `geometry_family` spans
-- point through graph in one table.
--
-- [UNMIRROR] THE PRIMARY KEY IS BACK, and so are the secondary indexes. The
-- baseline drops both and is explicit that this is not a modelling decision:
-- "DuckDB 1.5.2 fatal-aborts the process during ART index maintenance when a
-- re-apply retires current rows ... A DuckDB upgrade is unavailable". That is an
-- engine bug with a version pin around it. Postgres does not have it.
--
-- Safe to make `id` a real key, checked against the write path rather than
-- assumed: `bulk_insert_features` never reissues an id. A retired row keeps its
-- id forever, the branch-3 retire-then-insert takes a FRESH id, and caller-
-- supplied deterministic ids are filtered through a `taken_ids` lookup against
-- current AND retired rows first. The primary key turns that from a property the
-- code maintains into one the database enforces — and the failure it would catch
-- is a known one, previously seen as "N referenced feature id(s) are not current"
-- from a downstream FK check reading a retired twin.

CREATE TABLE @curated@.feature (
    id                   UUID NOT NULL PRIMARY KEY,
    project_id           UUID NOT NULL REFERENCES projects(id),  -- [D1]
    feature_type_id      UUID NOT NULL REFERENCES @curated@.feature_type(id),
    type_slug            TEXT NOT NULL,
    -- [UNMIRROR] Real FKs. The baseline enforces both in the repository, one
    -- because DuckDB has no cross-schema foreign keys and the other because
    -- catalog.ingestion_run is a forward reference at its migration step. This
    -- file has neither problem.
    source_id            UUID NOT NULL REFERENCES @catalog@.data_source(id),
    -- [SAME] No foreign key, and this is the third correction of its kind in
    -- this file. `ingestion_run_id` reads as a reference and is a LINEAGE token:
    -- `indicators/builtins/walkability_benchmark.py` mints a fresh id for the
    -- bootstrap write and says why — "the bootstrap path runs at the
    -- single-writer-per-project boundary, so allocating a fresh ingestion_run id
    -- is safe" — and that id is never opened as a run. That is production code,
    -- not test convenience, so the constraint would break a shipped path.
    --
    -- The rule this file has now learned three times: a column holding an id
    -- cannot carry a key unless EVERY writer resolves it. `config_snapshot_id`
    -- and `scenario_delta.target_feature_id` were the first two.
    ingestion_run_id     UUID NOT NULL,
    geometry             geometry NOT NULL CHECK (ST_SRID(geometry) <> 0),
    name                 TEXT,
    source_record_ref    TEXT NOT NULL,
    attributes_json      JSONB NOT NULL DEFAULT '{}',
    valid_from           TIMESTAMPTZ NOT NULL,
    valid_to             TIMESTAMPTZ,
    is_current           BOOLEAN NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [UNMIRROR] Current-row uniqueness, in the database. The baseline: "Current-row
-- uniqueness on feature and observation is enforced at the repository layer
-- because DuckDB v1.5 does not support partial unique indexes."
--
-- The tuple is read off the write path, not the prose: `bulk_insert_features`
-- pre-fetches current rows by (feature_type_id, source_id, source_record_ref) and
-- rejects a batch containing two writes with the same one. project_id is implied
-- by feature_type_id, and is in the index anyway so a tenant's rows sort together
-- and the index can serve a project-scoped scan on its own.
CREATE UNIQUE INDEX ux_feature_current_identity
    ON @curated@.feature (project_id, feature_type_id, source_id, source_record_ref)
    WHERE is_current;

-- [PG] Partial GiST, where the baseline has an unfiltered RTREE. Every bbox read
-- goes through serving.feature_v, which is `WHERE is_current`, so the retired
-- history was being indexed for nobody. DuckDB has no partial index of any kind.
CREATE INDEX gix_feature_geometry
    ON @curated@.feature USING GIST (geometry)
    WHERE is_current;

-- [UNMIRROR] The read paths the baseline names as the ones it is giving up on —
-- "list_current_features by type / source_record_ref ... are filtered columnar
-- scans, fast at single-city scale". Columnar scans stop being fast when the
-- table holds every project on the server rather than one city.
CREATE INDEX ix_feature_current_type
    ON @curated@.feature (project_id, type_slug)
    WHERE is_current;

-- [D1] Plain project_id indexes on every per-project table. They are not
-- decoration: the DuckDB edition deletes a project by deleting its FILE, and
-- under one shared schema that becomes row deletion across sixteen tables. Every
-- one of those deletes makes Postgres prove no child references the parent, and
-- an uncovered foreign key turns each proof into a sequential scan of a table
-- holding every project on the server.
--
-- These are plain rather than partial deliberately — a partial index cannot serve
-- that proof, so `WHERE is_current` here would leave the key uncovered while
-- appearing to cover it.
--
-- ON DELETE CASCADE is the obvious next question and is NOT answered here.
-- Deleting the file is semantically a cascade, so it is probably the faithful
-- translation, but it is a deletion-path decision that belongs with the adapter
-- where it can be tested against the real deletion service. A wrong cascade
-- deletes data silently.
CREATE INDEX ix_feature_project ON @curated@.feature (project_id);
CREATE INDEX ix_feature_ingestion_run ON @curated@.feature (ingestion_run_id);
CREATE INDEX ix_feature_source ON @curated@.feature (source_id);
CREATE INDEX ix_feature_type_id ON @curated@.feature (feature_type_id);

-- ---- curated.observation ------------------------------------------
--
-- Long-format measured/derived values. Exactly one of value_numeric /
-- value_text / value_json is populated unless quality_flag = 'null'.
--
-- [UNMIRROR] Primary key and foreign key both restored. The baseline has neither,
-- and names the reason for each: the ART abort for the key ("Failed to append to
-- PRIMARY_observation_0"), and "DuckDB v1.x blocks UPDATE on a parent row whose
-- PK is referenced by a child FK" for the reference to curated.feature — which
-- would make the retire-then-insert on features unworkable. Postgres allows an
-- UPDATE on a referenced parent, so the reference is real here.

CREATE TABLE @curated@.observation (
    id                  UUID NOT NULL PRIMARY KEY,
    project_id          UUID NOT NULL REFERENCES projects(id),  -- [D1]
    feature_id          UUID NOT NULL REFERENCES @curated@.feature(id),
    source_id           UUID NOT NULL REFERENCES @catalog@.data_source(id),
    -- [SAME] Lineage token, not an enforced reference (see curated.feature).
    ingestion_run_id    UUID NOT NULL,
    attribute_key       TEXT NOT NULL,
    value_type          value_type NOT NULL,
    value_numeric       DOUBLE PRECISION,
    value_text          TEXT,
    value_json          JSONB,
    unit                TEXT,
    quality_flag        quality_flag NOT NULL DEFAULT 'ok',
    confidence          DOUBLE PRECISION,
    lineage_json        JSONB NOT NULL DEFAULT '{}',
    valid_from          TIMESTAMPTZ NOT NULL,
    valid_to            TIMESTAMPTZ,
    is_current          BOOLEAN NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- [SAME] Value-column-union invariant, per 06_CANONICAL_DATA_MODEL.md.
    CHECK (
        quality_flag = 'null'
        OR (
            (CASE WHEN value_numeric IS NOT NULL THEN 1 ELSE 0 END)
          + (CASE WHEN value_text    IS NOT NULL THEN 1 ELSE 0 END)
          + (CASE WHEN value_json    IS NOT NULL THEN 1 ELSE 0 END) = 1
        )
    ),
    CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0))
);

-- [UNMIRROR] Current-row uniqueness. Read off `bulk_upsert_current_observations`,
-- which retires by exactly this pair: one UPDATE per attribute_key filtering
-- feature_id IN (...). feature_id alone determines the project, so project_id is
-- not in the key.
CREATE UNIQUE INDEX ux_observation_current_identity
    ON @curated@.observation (feature_id, attribute_key)
    WHERE is_current;

-- [UNMIRROR] The read path the baseline gives up on: "list_current_observations /
-- list_current_values, keyed by attribute_key (+ feature_type join)".
CREATE INDEX ix_observation_current_attribute
    ON @curated@.observation (project_id, attribute_key)
    WHERE is_current;

CREATE INDEX ix_observation_project ON @curated@.observation (project_id);
CREATE INDEX ix_observation_feature ON @curated@.observation (feature_id);
CREATE INDEX ix_observation_ingestion_run ON @curated@.observation (ingestion_run_id);
CREATE INDEX ix_observation_source ON @curated@.observation (source_id);

-- ---- catalog.file_asset -------------------------------------------

CREATE TABLE @catalog@.file_asset (
    id                  UUID NOT NULL PRIMARY KEY,
    project_id          UUID NOT NULL REFERENCES projects(id),  -- [D1]
    source_id           UUID REFERENCES @catalog@.data_source(id),
    -- [UNMIRROR] Real FK; a forward reference in the baseline's migration order.
    ingestion_run_id    UUID REFERENCES @catalog@.ingestion_run(id),
    zone                asset_zone NOT NULL,
    -- ADR 0008 D2: a relative key resolved through a locator, never an absolute
    -- filesystem URI. The column shape is the same either way; what must not
    -- happen is an absolute local path being written into it.
    storage_uri         TEXT NOT NULL,
    format              TEXT NOT NULL,
    crs                 TEXT,
    resolution          TEXT,
    bounds_json         JSONB NOT NULL DEFAULT '{}',
    sha256              TEXT,
    size_bytes          BIGINT,
    metadata_json       JSONB NOT NULL DEFAULT '{}',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [D1] Project-scoped. The baseline's global `UNIQUE (storage_uri)` would, under
-- one shared schema and D2's relative keys, make two projects unable to hold the
-- same relative path — which every project has, since the paths are relative to
-- the project.
CREATE UNIQUE INDEX ux_file_asset_storage_uri
    ON @catalog@.file_asset (project_id, storage_uri);
CREATE INDEX ix_file_asset_run ON @catalog@.file_asset (ingestion_run_id);
CREATE INDEX ix_file_asset_source ON @catalog@.file_asset (source_id);

-- ---- Scenarios ----------------------------------------------------
--
-- Chain depth <= 5 and cycle prevention stay at the repository layer
-- (resolve_ancestor_chain): both are properties of a path, not of a row, and a
-- CHECK cannot see a path. Postgres could express them in a trigger; that trades
-- a readable Python function for an invisible one, so it does not.

CREATE TABLE @catalog@.scenario (
    id                       UUID NOT NULL PRIMARY KEY,
    -- [UNMIRROR] Real FK. "cross-DB application-level reference" in the baseline;
    -- one database here, so it is enforced.
    project_id               UUID NOT NULL REFERENCES projects(id),
    name                     TEXT NOT NULL,
    description              TEXT,
    parent_scenario_id       UUID REFERENCES @catalog@.scenario(id),
    -- [SAME] Lineage token, not an enforced reference (see ingestion_run).
    config_snapshot_id       UUID NOT NULL,
    created_by               TEXT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [SAME] Scenario name is project-unique — already project-scoped in the
-- baseline, because project_id was already a column here.
CREATE UNIQUE INDEX ux_scenario_project_name
    ON @catalog@.scenario (project_id, name);

CREATE INDEX ix_scenario_parent ON @catalog@.scenario (parent_scenario_id);
CREATE INDEX ix_scenario_config_snapshot ON @catalog@.scenario (config_snapshot_id);

CREATE TABLE @curated@.scenario_delta (
    id                              UUID NOT NULL PRIMARY KEY,
    project_id                      UUID NOT NULL REFERENCES projects(id),  -- [D1]
    -- [UNMIRROR] Real FKs; cross-schema, which DuckDB has no form of.
    scenario_id                     UUID NOT NULL REFERENCES @catalog@.scenario(id),
    delta_kind                      scenario_delta_kind NOT NULL,
    target_feature_type_slug        TEXT,
    -- [SAME] No foreign key, and this corrects an earlier version of this file.
    -- A `feature_add` delta names the feature it INTRODUCES: that row exists only
    -- in `payload_json` until the overlay materialises it at read time, and it is
    -- never inserted into `feature`. A reference here would make the commonest
    -- scenario delta impossible to write.
    target_feature_id               UUID,
    target_attribute_key            TEXT,
    payload_json                    JSONB NOT NULL DEFAULT '{}',
    derived_from_ingestion_run_id   UUID REFERENCES @catalog@.ingestion_run(id),
    created_at                      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- [SAME] The three shape rules, unchanged.
    CHECK (
        delta_kind NOT IN ('feature_remove', 'observation_override', 'observation_remove')
        OR target_feature_id IS NOT NULL
    ),
    CHECK (
        delta_kind NOT IN ('observation_override', 'observation_remove')
        OR target_attribute_key IS NOT NULL
    ),
    CHECK (delta_kind <> 'feature_add' OR target_feature_type_slug IS NOT NULL)
);

CREATE INDEX ix_delta_project ON @curated@.scenario_delta (project_id);
CREATE INDEX ix_delta_scenario_kind
    ON @curated@.scenario_delta (scenario_id, delta_kind);
CREATE INDEX ix_delta_target_feature
    ON @curated@.scenario_delta (target_feature_id);
CREATE INDEX ix_delta_ingestion_run
    ON @curated@.scenario_delta (derived_from_ingestion_run_id);

-- ---- curated.feature_relationship ---------------------------------
--
-- Three v1 kinds: spatial_containment (transitive — descendants/ancestors
-- recomputed on read), network_proximity, euclidean_proximity. There is no
-- materialized transitive-closure table, deliberately, and this port does not
-- reintroduce one: containment hierarchies are depth <= 2, so a read-time walk is
-- sub-millisecond, and the closure's parallel maintenance was retired as the
-- riskiest code in the storage layer.
--
-- [UNMIRROR] Primary key, foreign keys and secondary indexes all restored — the
-- baseline drops the lot for the ART abort and the UPDATE-on-referenced-parent
-- blocker, both DuckDB-only.

CREATE TABLE @curated@.feature_relationship (
    id                            UUID NOT NULL PRIMARY KEY,
    project_id                    UUID NOT NULL REFERENCES projects(id),  -- [D1]
    parent_feature_id             UUID NOT NULL REFERENCES @curated@.feature(id),
    child_feature_id              UUID NOT NULL REFERENCES @curated@.feature(id),
    relationship_kind             relationship_kind NOT NULL,
    relationship_metric           relationship_metric,
    distance_m                    DOUBLE PRECISION,
    -- [SAME] Lineage token, not an enforced reference (see curated.feature).
    derived_from_ingestion_run_id UUID NOT NULL,
    scenario_id                   UUID REFERENCES @catalog@.scenario(id),
    is_removal                    BOOLEAN NOT NULL DEFAULT false,
    metadata_json                 JSONB NOT NULL DEFAULT '{}',
    valid_from                    TIMESTAMPTZ NOT NULL,
    valid_to                      TIMESTAMPTZ,
    is_current                    BOOLEAN NOT NULL,
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- [SAME] Containment kinds carry no metric or distance; proximity kinds
    -- carry both.
    CHECK (
        (relationship_kind = 'spatial_containment'
            AND relationship_metric IS NULL AND distance_m IS NULL)
        OR (relationship_kind <> 'spatial_containment'
            AND relationship_metric IS NOT NULL)
    ),
    CHECK (NOT is_removal OR scenario_id IS NOT NULL)
);

-- [UNMIRROR] The "per-kind partial-unique invariants" the baseline defers, with
-- the promise attached: "PostgreSQL gets the partial unique indexes from day
-- one." Two indexes, because the two kinds have genuinely different keys — both
-- read off the retire predicates in
-- FeatureRelationshipRepository.bulk_upsert_current_relationships rather than off
-- the prose:
--
--   containment  retires by child, "AND scenario_id IS NULL AND
--                relationship_kind = ?"          -> one parent per child per kind
--   proximity    retires by child, "AND scenario_id IS NULL AND
--                relationship_kind = ? AND relationship_metric ... AND
--                parent_feature_id = ?"          -> one edge per (parent, child,
--                                                   kind, metric)
--
-- [PG] NULLS NOT DISTINCT on both, and here it is exactly right — the opposite
-- conclusion from the global tier's project-uniqueness index, for a reason worth
-- keeping straight. There the folded column was an idempotency key that is NULL
-- on nearly every row, so folding rejected ordinary inserts. Here the folded
-- columns are `scenario_id` (NULL means baseline, ONE namespace) and
-- `relationship_metric` (NULL only for containment, where it is fixed), and the
-- retire predicates say `IS NULL` explicitly. Two baseline containment edges for
-- one child MUST collide, and without this they would not.
CREATE UNIQUE INDEX ux_relationship_current_containment
    ON @curated@.feature_relationship (child_feature_id, relationship_kind, scenario_id)
    NULLS NOT DISTINCT
    WHERE is_current AND relationship_kind = 'spatial_containment';

CREATE UNIQUE INDEX ux_relationship_current_proximity
    ON @curated@.feature_relationship (
        parent_feature_id, child_feature_id, relationship_kind,
        relationship_metric, scenario_id
    )
    NULLS NOT DISTINCT
    WHERE is_current AND relationship_kind <> 'spatial_containment';

-- [UNMIRROR] Read/retire support. `retire_current_for_retired_features` and the
-- closure walk both traverse parent->child and child->parent.
-- Deliberately NOT partial, unlike the read indexes on feature and observation.
-- These two are also the foreign-key indexes for parent_feature_id and
-- child_feature_id, and Postgres cannot use a partial index for the scan that
-- proves a parent has no children — so a `WHERE is_current` here would leave both
-- foreign keys uncovered while looking like it had covered them. Retired rows are
-- a minority of this table, so the partial form saved little anyway.
CREATE INDEX ix_relationship_parent
    ON @curated@.feature_relationship (parent_feature_id, relationship_kind);
CREATE INDEX ix_relationship_child
    ON @curated@.feature_relationship (child_feature_id, relationship_kind);
CREATE INDEX ix_relationship_project
    ON @curated@.feature_relationship (project_id);
CREATE INDEX ix_relationship_ingestion_run
    ON @curated@.feature_relationship (derived_from_ingestion_run_id);
CREATE INDEX ix_relationship_scenario
    ON @curated@.feature_relationship (scenario_id);

-- ---- Indicator results --------------------------------------------

CREATE TABLE @curated@.indicator_result_set (
    id                          UUID NOT NULL PRIMARY KEY,
    project_id                  UUID NOT NULL REFERENCES projects(id),  -- [D1]
    indicator_slug              TEXT NOT NULL
                                REFERENCES @curated@.indicator_definition(slug),
    -- [SAME] No FK: task_run_id names a row in the SQLite control plane.
    task_run_id                 UUID NOT NULL,
    -- [UNMIRROR] Real FKs; cross-schema or cross-database in the baseline.
    scenario_id                 UUID REFERENCES @catalog@.scenario(id),
    -- Travel mode is a result-set dimension: walking, cycling and driving results
    -- coexist for the same indicator and scenario.
    network_mode                TEXT,
    source_ingestion_run_id     UUID REFERENCES @catalog@.ingestion_run(id),
    -- [SAME] Lineage token, not an enforced reference (see ingestion_run).
    config_snapshot_id          UUID NOT NULL,
    parameters_hash             TEXT NOT NULL,
    parameters_json             JSONB NOT NULL DEFAULT '{}',
    input_fingerprint           TEXT NOT NULL,
    code_version                TEXT NOT NULL,
    status                      result_set_status NOT NULL,
    lineage_json                JSONB NOT NULL DEFAULT '{}',
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at                TIMESTAMPTZ
);

-- [UNMIRROR] The duplicate-run guard the baseline states and then defers:
-- "(indicator_slug, input_fingerprint, scenario_id) where status IN ('running',
-- 'succeeded')) is enforced at the repository layer ... DuckDB v1.5 doesn't
-- support partial unique indexes."
--
-- network_mode joins the key. It is a result-set dimension the guard's original
-- statement predates — 0010 exists precisely because a walking baseline was being
-- compared against a cycling scenario — and without it the second travel mode for
-- one indicator would be refused as a duplicate.
CREATE UNIQUE INDEX ux_result_set_live_identity
    ON @curated@.indicator_result_set (
        project_id, indicator_slug, input_fingerprint, scenario_id, network_mode
    )
    NULLS NOT DISTINCT
    WHERE status IN ('running', 'succeeded');

-- [UNMIRROR] Serving reads the newest succeeded set per (indicator, scenario,
-- mode); the baseline has no index at all here because "the worker mutates status
-- as result sets complete, and DuckDB 1.5.2 ART maintenance can fatal-abort on
-- mutated rows". Ordering columns are in the index so the DISTINCT ON below can
-- walk it instead of sorting the table.
CREATE INDEX ix_result_set_serving
    ON @curated@.indicator_result_set (
        project_id, indicator_slug, scenario_id, network_mode,
        completed_at DESC NULLS LAST, created_at DESC, id DESC
    )
    WHERE status = 'succeeded';

CREATE INDEX ix_result_set_project ON @curated@.indicator_result_set (project_id);
CREATE INDEX ix_result_set_scenario ON @curated@.indicator_result_set (scenario_id);
CREATE INDEX ix_result_set_ingestion_run
    ON @curated@.indicator_result_set (source_ingestion_run_id);
CREATE INDEX ix_result_set_config_snapshot
    ON @curated@.indicator_result_set (config_snapshot_id);
CREATE INDEX ix_result_set_slug ON @curated@.indicator_result_set (indicator_slug);

-- Long-format per-feature result rows. Same value-column-union invariant as
-- curated.observation.
--
-- [UNMIRROR] Primary key and both foreign keys restored; the baseline drops them
-- for the UPDATE-on-referenced-parent blocker and the ART abort. `feature_id`
-- integrity was being enforced by IndicatorResultRepository.write_indicator_results
-- validating every id against curated.feature inside the transaction — the
-- database does it now, and the validating query can go once the adapter is
-- written.
CREATE TABLE @curated@.indicator_result (
    id                  UUID NOT NULL PRIMARY KEY,
    project_id          UUID NOT NULL REFERENCES projects(id),  -- [D1]
    result_set_id       UUID NOT NULL REFERENCES @curated@.indicator_result_set(id),
    feature_id          UUID NOT NULL REFERENCES @curated@.feature(id),
    value_type          value_type NOT NULL,
    value_numeric       DOUBLE PRECISION,
    value_text          TEXT,
    value_json          JSONB,
    unit                TEXT,
    quality_flag        quality_flag NOT NULL DEFAULT 'ok',
    confidence          DOUBLE PRECISION,
    status              indicator_result_status NOT NULL DEFAULT 'ok',
    lineage_json        JSONB NOT NULL DEFAULT '{}',
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        quality_flag = 'null'
        OR (
            (CASE WHEN value_numeric IS NOT NULL THEN 1 ELSE 0 END)
          + (CASE WHEN value_text    IS NOT NULL THEN 1 ELSE 0 END)
          + (CASE WHEN value_json    IS NOT NULL THEN 1 ELSE 0 END) = 1
        )
    ),
    CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0))
);

-- [UNMIRROR] The join serving.indicator_result_current_v makes, on the table the
-- baseline says is "bulk (re)inserted on every apply". A result set is read whole;
-- feature_id is included so the read is index-only for the map's value lookup.
-- Non-partial for the same reason as the relationship indexes above: this is
-- also result_set_id's foreign-key index, and `DELETE FROM curated.indicator_result`
-- followed by `DELETE FROM curated.indicator_result_set` (indicator_result.py:551)
-- is a real code path whose second statement scans this table.
CREATE INDEX ix_indicator_result_set
    ON @curated@.indicator_result (result_set_id, feature_id);
CREATE INDEX ix_indicator_result_feature
    ON @curated@.indicator_result (feature_id);
CREATE INDEX ix_indicator_result_project
    ON @curated@.indicator_result (project_id);

-- ---- Reports ------------------------------------------------------

CREATE TABLE @curated@.report_run (
    id                          UUID NOT NULL PRIMARY KEY,
    project_id                  UUID NOT NULL REFERENCES projects(id),  -- [D1]
    report_slug                 TEXT NOT NULL
                                REFERENCES @curated@.report_definition(slug),
    -- [SAME] No FK: the control plane is a different store.
    task_run_id                 UUID NOT NULL,
    -- [SAME] Lineage token, not an enforced reference (see ingestion_run).
    config_snapshot_id          UUID NOT NULL,
    language                    TEXT NOT NULL,
    parameters_json             JSONB NOT NULL DEFAULT '{}',
    sources_json                JSONB NOT NULL DEFAULT '{}',
    indicator_result_set_ids    JSONB NOT NULL DEFAULT '[]',
    output_asset_id             UUID REFERENCES @catalog@.file_asset(id),
    status                      report_run_status NOT NULL,
    error                       TEXT,
    started_at                  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at                TIMESTAMPTZ
);

CREATE INDEX ix_report_run_status
    ON @curated@.report_run (status, started_at DESC);
CREATE INDEX ix_report_run_slug
    ON @curated@.report_run (report_slug, language);
CREATE INDEX ix_report_run_project ON @curated@.report_run (project_id);
CREATE INDEX ix_report_run_output_asset ON @curated@.report_run (output_asset_id);
CREATE INDEX ix_report_run_config_snapshot
    ON @curated@.report_run (config_snapshot_id);

-- ---- Cross-database publication marker ----------------------------
--
-- The project commit precedes the control-plane commit; this marker carries every
-- value the reconciler needs to finish publication without reconstructing
-- historical state from current code.

CREATE TABLE @catalog@.phase_output_marker (
    phase_output_id          UUID NOT NULL PRIMARY KEY,
    project_id               UUID NOT NULL REFERENCES projects(id),  -- [D1]
    -- [SAME] No FKs on the workflow ids: the control plane is a different store.
    workflow_run_id          UUID NOT NULL,
    phase_run_id             UUID NOT NULL,
    phase_key                TEXT NOT NULL,
    scenario_id              UUID REFERENCES @catalog@.scenario(id),
    scenario_key             TEXT NOT NULL,
    generation               INTEGER CHECK (generation IS NULL OR generation >= 1),
    input_fingerprint        TEXT NOT NULL,
    semantic_fingerprint     TEXT,
    upstream_output_ids_json JSONB NOT NULL DEFAULT '[]',
    artifact_manifest_json   JSONB NOT NULL DEFAULT '{}',
    validation_result_json   JSONB,
    invalidates_json         JSONB NOT NULL DEFAULT '[]',
    committed_at             TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [SAME] Globally unique on phase_run_id, NOT scoped by project. A phase run id
-- comes from the control plane and is unique there; scoping it per project would
-- let two projects claim one phase run, which is the thing this marker exists to
-- make impossible.
CREATE INDEX ix_phase_output_marker_project
    ON @catalog@.phase_output_marker (project_id);
CREATE UNIQUE INDEX ux_phase_output_marker_phase_run
    ON @catalog@.phase_output_marker (phase_run_id);
CREATE INDEX ix_phase_output_marker_workflow
    ON @catalog@.phase_output_marker (workflow_run_id);
CREATE INDEX ix_phase_output_marker_scenario
    ON @catalog@.phase_output_marker (scenario_id);

-- ---- Loader output manifest ---------------------------------------

CREATE TABLE @catalog@.loader_output_manifest (
    -- [UNMIRROR] The primary key is also a real FK now: one manifest per
    -- succeeded ingestion run.
    ingestion_run_id        UUID NOT NULL PRIMARY KEY
                            REFERENCES @catalog@.ingestion_run(id),
    project_id              UUID NOT NULL REFERENCES projects(id),  -- [D1]
    integration_role        TEXT NOT NULL,
    produced_feature_types  JSONB NOT NULL DEFAULT '[]',
    feature_digests_json    JSONB NOT NULL DEFAULT '{}',
    feature_count           INTEGER NOT NULL DEFAULT 0,
    observation_count       INTEGER NOT NULL DEFAULT 0,
    relationship_count      INTEGER NOT NULL DEFAULT 0,
    batch_details_json      JSONB NOT NULL DEFAULT '{}',
    standardized_asset_json JSONB,
    raw_asset_json          JSONB,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_loader_output_manifest_project
    ON @catalog@.loader_output_manifest (project_id);

-- ---- Input generations --------------------------------------------
--
-- Constant-time indicator input identity: row-level lineage digests scale with
-- city cardinality and were being rebuilt for every grouped indicator. These
-- tokens are bumped by the legal canonical write paths in the same transaction as
-- their data mutation.

CREATE TABLE @catalog@.input_generation (
    project_id   UUID NOT NULL REFERENCES projects(id),  -- [D1]
    domain       generation_domain NOT NULL,
    scope_key    TEXT NOT NULL,
    generation   UUID NOT NULL,
    changed_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (project_id, domain, scope_key)
);

-- [UNMIRROR] The baseline's 0012 ends with four INSERT ... SELECT statements that
-- backfill this table from existing rows. They are deliberately NOT ported, and
-- not because they are hard: they exist so that DuckDB files created before 0012
-- gain generations without a reset. Postgres has no such files — this whole
-- schema is applied to an empty database in one pass, so every one of those
-- SELECTs would read an empty table.
--
-- If a backfill is ever needed here, the trap is in the scope_key format, not the
-- SQL. The baseline builds it with `to_json(list_value(a, b))`, which DuckDB
-- renders compactly as ["a","b"], and the adapter's `scope_key()` matches with
-- `json.dumps(..., separators=(",", ":"))`. Postgres's json_build_array and
-- jsonb_build_array BOTH render ["a", "b"] with a space (measured), so a
-- literal translation would write keys that no lookup ever matches.

-- ---- Serving views ------------------------------------------------
--
-- The supported read contract for APIs and tile services. Scenario overlay is
-- applied by the repository at read time, not by these views; the comparison view
-- exposes per-feature baseline-vs-scenario deltas once an indicator has been
-- computed under both.
--
-- [D1] Every view carries `project_id` through. Under one shared schema a caller
-- that cannot filter by tenant in the view has to drop back to the base tables,
-- which is exactly what the views exist to prevent.

CREATE OR REPLACE VIEW @serving@.feature_v AS
SELECT
    id              AS feature_id,
    project_id,
    type_slug,
    geometry,
    attributes_json
FROM @curated@.feature
WHERE is_current = true;

CREATE OR REPLACE VIEW @serving@.observation_current_v AS
SELECT
    o.id                AS observation_id,
    o.project_id,
    o.feature_id,
    o.attribute_key,
    o.value_type,
    o.value_numeric,
    o.value_text,
    o.value_json,
    o.unit,
    o.quality_flag,
    o.confidence,
    o.valid_from,
    o.valid_to,
    o.created_at
FROM @curated@.observation o
WHERE o.is_current = true;

CREATE OR REPLACE VIEW @serving@.indicator_definition_v AS
SELECT *
FROM @curated@.indicator_definition
WHERE status = 'active';

CREATE OR REPLACE VIEW @serving@.indicator_input_v AS
SELECT i.*
FROM @curated@.indicator_input i
JOIN @curated@.indicator_definition d ON d.slug = i.indicator_slug
WHERE d.status = 'active';

-- Most-recent succeeded result set per project, indicator, scenario and mode.
--
-- [PG] DISTINCT ON, where the baseline uses ROW_NUMBER() in a subquery filtered
-- to rank 1 and then strips the rank with `SELECT * EXCLUDE (_dedup_rank)`.
-- EXCLUDE is DuckDB syntax with no Postgres equivalent, so this had to be
-- rewritten rather than copied; DISTINCT ON is both the idiomatic Postgres form
-- and the faster one, because it stops at the first row of each group instead of
-- ranking every row and discarding all but one. ix_result_set_serving is built in
-- exactly this order so the planner can walk it rather than sort.
--
-- NULLs: DISTINCT ON groups them together, matching PARTITION BY, so a baseline
-- (scenario_id IS NULL) set still forms one group. `DESC NULLS LAST` is spelled
-- out because Postgres defaults DESC to NULLS FIRST — a set that has not
-- completed must not outrank one that has.
CREATE OR REPLACE VIEW @serving@.indicator_result_set_v AS
SELECT DISTINCT ON (rs.project_id, rs.indicator_slug, rs.scenario_id, rs.network_mode)
    rs.*
FROM @curated@.indicator_result_set rs
WHERE rs.status = 'succeeded'
ORDER BY
    rs.project_id, rs.indicator_slug, rs.scenario_id, rs.network_mode,
    rs.completed_at DESC NULLS LAST, rs.created_at DESC, rs.id DESC;

-- Joins result rows with their result set so the API can read by
-- (indicator_slug, scenario_id) without composing the join itself.
CREATE OR REPLACE VIEW @serving@.indicator_result_current_v AS
SELECT
    r.feature_id,
    rs.project_id,
    rs.indicator_slug,
    rs.id            AS result_set_id,
    rs.scenario_id,
    rs.network_mode,
    r.value_numeric,
    r.value_text,
    r.value_json,
    r.unit,
    r.quality_flag,
    r.computed_at
FROM @curated@.indicator_result r
JOIN @serving@.indicator_result_set_v rs ON rs.id = r.result_set_id
WHERE r.status = 'ok';

-- Baseline-vs-scenario per feature for one indicator, within one travel mode.
--
-- [SAME] This is 0010's definition, not 0007's. 0007 joined only on feature and
-- indicator, which compares a walking baseline against a cycling scenario once
-- both modes coexist; 0010 added `scen.network_mode = base.network_mode` to fix
-- it. Only the fixed form is ported — a Postgres database has no history in which
-- the broken one was ever current.
CREATE OR REPLACE VIEW @serving@.indicator_result_compare_v AS
SELECT
    base.feature_id,
    base.project_id,
    base.indicator_slug,
    scen.scenario_id,
    scen.network_mode,
    base.value_numeric    AS baseline_value_numeric,
    scen.value_numeric    AS scenario_value_numeric,
    base.value_json       AS baseline_value_json,
    scen.value_json       AS scenario_value_json,
    (scen.value_numeric - base.value_numeric) AS delta_numeric
FROM @serving@.indicator_result_current_v base
JOIN @serving@.indicator_result_current_v scen
    ON  scen.feature_id     = base.feature_id
    AND scen.indicator_slug = base.indicator_slug
    AND scen.network_mode   = base.network_mode
    AND scen.scenario_id IS NOT NULL
WHERE base.scenario_id IS NULL;
