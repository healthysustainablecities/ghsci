-- Per-project DB schema — serving views.
--
-- Per docs/architecture/06_CANONICAL_DATA_MODEL.md "Serving views":
-- the supported read contract for APIs and tile services. M2's
-- ServingRepository ports query these views; the DuckDB adapter
-- (M4) translates the Pydantic-typed read methods into SELECTs.
--
-- Scenario overlay is applied by the repository at read time, not
-- by these views (the views show baseline current state); the
-- comparison view exposes per-feature baseline-vs-scenario deltas
-- once an indicator has been computed under both.

-- ---- serving.feature_v --------------------------------------------
CREATE OR REPLACE VIEW serving.feature_v AS
SELECT
    id              AS feature_id,
    type_slug,
    geometry,
    attributes_json
FROM curated.feature
WHERE is_current = true;

-- ---- serving.observation_current_v --------------------------------
CREATE OR REPLACE VIEW serving.observation_current_v AS
SELECT
    o.id                AS observation_id,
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
FROM curated.observation o
WHERE o.is_current = true;

-- ---- serving.indicator_definition_v -------------------------------
CREATE OR REPLACE VIEW serving.indicator_definition_v AS
SELECT *
FROM curated.indicator_definition
WHERE status = 'active';

-- ---- serving.indicator_input_v ------------------------------------
CREATE OR REPLACE VIEW serving.indicator_input_v AS
SELECT i.*
FROM curated.indicator_input i
JOIN curated.indicator_definition d ON d.slug = i.indicator_slug
WHERE d.status = 'active';

-- ---- serving.indicator_result_set_v -------------------------------
-- Most-recent succeeded result set per indicator, scenario and travel mode.
CREATE OR REPLACE VIEW serving.indicator_result_set_v AS
SELECT * EXCLUDE (_dedup_rank)
FROM (
    SELECT
        rs.*,
        ROW_NUMBER() OVER (
            PARTITION BY rs.indicator_slug, rs.scenario_id, rs.network_mode
            ORDER BY rs.completed_at DESC NULLS LAST, rs.created_at DESC, rs.id DESC
        ) AS _dedup_rank
    FROM curated.indicator_result_set rs
    WHERE rs.status = 'succeeded'
)
WHERE _dedup_rank = 1;

-- ---- serving.indicator_result_current_v ---------------------------
-- Joins result rows with their result_set so the API can read by
-- (indicator_slug, scenario_id) without composing the join itself.
CREATE OR REPLACE VIEW serving.indicator_result_current_v AS
SELECT
    r.feature_id,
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
FROM curated.indicator_result r
JOIN serving.indicator_result_set_v rs ON rs.id = r.result_set_id
WHERE r.status = 'ok';

-- ---- serving.indicator_result_compare_v ---------------------------
-- Baseline-vs-scenario per feature for one indicator. v1 surfaces
-- numeric delta only; categorical/array deltas use scenario_value_json.
CREATE OR REPLACE VIEW serving.indicator_result_compare_v AS
SELECT
    base.feature_id,
    base.indicator_slug,
    scen.scenario_id,
    base.value_numeric    AS baseline_value_numeric,
    scen.value_numeric    AS scenario_value_numeric,
    base.value_json       AS baseline_value_json,
    scen.value_json       AS scenario_value_json,
    (scen.value_numeric - base.value_numeric) AS delta_numeric
FROM serving.indicator_result_current_v base
JOIN serving.indicator_result_current_v scen
    ON  scen.feature_id     = base.feature_id
    AND scen.indicator_slug = base.indicator_slug
    AND scen.scenario_id IS NOT NULL
WHERE base.scenario_id IS NULL;
