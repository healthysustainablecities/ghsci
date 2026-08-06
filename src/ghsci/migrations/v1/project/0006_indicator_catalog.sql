-- Per-project DB schema — indicator catalog + result lifecycle.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md
-- "curated.indicator_definition" through "curated.indicator_result".
--
-- Duplicate-run guard on indicator_result_set ((indicator_slug,
-- input_fingerprint, scenario_id) where status IN ('running',
-- 'succeeded')) is enforced at the repository layer per the
-- architecture doc's revised note (DuckDB v1.5 doesn't support
-- partial unique indexes; see 02_DATABASE_ARCHITECTURE.md).

-- ---- curated.indicator_definition ---------------------------------
CREATE TABLE curated.indicator_definition (
    slug                    TEXT     PRIMARY KEY,
    name                    TEXT     NOT NULL,
    description             TEXT,
    category                TEXT,
    version                 TEXT     NOT NULL,
    status                  TEXT     NOT NULL,
    computation_kind        TEXT     NOT NULL,
    implementation_ref      TEXT     NOT NULL,
    result_grain            TEXT     NOT NULL,
    applies_to              JSON     NOT NULL DEFAULT '[]',
    value_type              TEXT     NOT NULL,
    unit                    TEXT,
    valid_min               DOUBLE,
    valid_max               DOUBLE,
    aggregation_method      TEXT,
    parameters_json         JSON     NOT NULL DEFAULT '{}',
    materializations_json   JSON     NOT NULL DEFAULT '{}',
    metadata_json           JSON     NOT NULL DEFAULT '{}',
    synced_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (status IN ('active', 'deprecated', 'experimental')),
    CHECK (computation_kind IN ('direct', 'derived', 'composite')),
    CHECK (value_type IN (
        'numeric', 'integer', 'boolean', 'text', 'categorical', 'object', 'array'
    )),
    CHECK (
        aggregation_method IS NULL
        OR aggregation_method IN (
            'sum', 'mean', 'median', 'min', 'max', 'weighted_mean'
        )
    )
);

-- ---- curated.indicator_input --------------------------------------
CREATE TABLE curated.indicator_input (
    indicator_slug              TEXT     NOT NULL REFERENCES curated.indicator_definition(slug),
    input_alias                 TEXT     NOT NULL,
    input_kind                  TEXT     NOT NULL,
    required                    BOOLEAN  NOT NULL DEFAULT true,
    feature_type_slug           TEXT,
    observation_attribute_key   TEXT,
    -- A 'feature_attribute' input names a key in curated.feature.attributes_json
    -- (e.g. analysis_region_overlap_fraction). It gets its own column rather than
    -- borrowing observation_attribute_key: the two name keys in different tables, and
    -- one column could not say which was meant.
    feature_attribute_key       TEXT,
    dependency_indicator_slug   TEXT,
    asset_role                  TEXT,
    cardinality                 TEXT     NOT NULL DEFAULT 'many',
    filters_json                JSON     NOT NULL DEFAULT '{}',
    metadata_json               JSON     NOT NULL DEFAULT '{}',
    PRIMARY KEY (indicator_slug, input_alias),
    CHECK (input_kind IN (
        'feature', 'feature_attribute', 'observation', 'indicator_result',
        'asset', 'parameter'
    )),
    CHECK (cardinality IN ('one', 'many'))
);

-- ---- curated.indicator_dependency ---------------------------------
CREATE TABLE curated.indicator_dependency (
    indicator_slug      TEXT     NOT NULL REFERENCES curated.indicator_definition(slug),
    depends_on_slug     TEXT     NOT NULL REFERENCES curated.indicator_definition(slug),
    dependency_role     TEXT,
    weight              DOUBLE,
    metadata_json       JSON     NOT NULL DEFAULT '{}',
    PRIMARY KEY (indicator_slug, depends_on_slug),
    CHECK (weight IS NULL OR (weight >= 0.0 AND weight <= 1.0))
);

-- ---- curated.indicator_result_set ---------------------------------
CREATE TABLE curated.indicator_result_set (
    id                          UUID     PRIMARY KEY,
    indicator_slug              TEXT     NOT NULL REFERENCES curated.indicator_definition(slug),
    -- task_run_id references the control plane task_runs.id; cross-DB
    -- application-level reference (ADR 0003 §11).
    task_run_id                     UUID     NOT NULL,
    -- baseline = NULL; references catalog.scenario.id — application-
    -- level (DuckDB has no cross-schema FK support).
    scenario_id                 UUID,
    -- Travel mode is a result-set dimension: walking, cycling and driving
    -- results coexist for the same indicator and scenario.
    network_mode                TEXT,
    -- source_ingestion_run_id references catalog.ingestion_run.id;
    -- application-level (cross-schema).
    source_ingestion_run_id     UUID,
    -- config_snapshot_id references project_config_snapshot.id in the
    -- global DB; cross-DB application-level reference.
    config_snapshot_id          UUID     NOT NULL,
    parameters_hash             TEXT     NOT NULL,
    parameters_json             JSON     NOT NULL DEFAULT '{}',
    input_fingerprint           TEXT     NOT NULL,
    code_version                TEXT     NOT NULL,
    status                      TEXT     NOT NULL,
    lineage_json                JSON     NOT NULL DEFAULT '{}',
    created_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at                TIMESTAMP,
    CHECK (status IN ('running', 'succeeded', 'failed', 'stale', 'cancelled'))
);

-- NOTE: no secondary ART indexes on indicator_result_set. The worker mutates
-- status as result sets complete, and DuckDB 1.5.2 ART maintenance can
-- fatal-abort on mutated rows during re-apply churn (same reason as
-- curated.feature/observation). Duplicate-run guards stay repository-level.

-- ---- curated.indicator_result -------------------------------------
-- Long-format per-feature result rows. Same value-column-union
-- invariant as curated.observation.
-- result_set_id and feature_id reference other tables; FK is omitted
-- because DuckDB v1.x blocks UPDATE on a parent row whose PK is
-- referenced by a child FK (even when the updated column is unrelated
-- to the FK). Enforced by IndicatorResultRepository.write_indicator_results,
-- which validates every feature_id against curated.feature inside the
-- same transaction (atomic() in src/ghsci/storage/duckdb/transactions.py).
-- See test_atomicity_contract.py::test_indicator_results_reject_unknown_feature_id.
CREATE TABLE curated.indicator_result (
    id                  UUID     NOT NULL,
    result_set_id       UUID     NOT NULL,
    feature_id          UUID     NOT NULL,
    value_type          TEXT     NOT NULL,
    value_numeric       DOUBLE,
    value_text          TEXT,
    value_json          JSON,
    unit                TEXT,
    quality_flag        TEXT     NOT NULL DEFAULT 'ok',
    confidence          DOUBLE,
    status              TEXT     NOT NULL DEFAULT 'ok',
    lineage_json        JSON     NOT NULL DEFAULT '{}',
    computed_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (value_type IN (
        'numeric', 'integer', 'boolean', 'text', 'categorical', 'object', 'array'
    )),
    CHECK (quality_flag IN (
        'null', 'ok', 'low_coverage', 'imputed', 'interpolated', 'suspect'
    )),
    CHECK (status IN ('ok', 'stale', 'superseded')),
    -- Value-column-union invariant.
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

-- NOTE: no ART secondary indexes on indicator_result. These rows are bulk
-- (re)inserted on every apply; filtered columnar scans are preferred over
-- risking DuckDB 1.5.2 ART maintenance aborts on re-apply (same reason as
-- curated.feature/observation).
