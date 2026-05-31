-- Per-project DB schema — dedup serving indicator-result views.
--
-- 0007 defined serving.indicator_result_set_v / indicator_result_current_v
-- as a plain ``status = 'succeeded'`` filter. When more than one succeeded
-- result_set exists for the same (indicator_slug, scenario_id) — e.g. after
-- a re-apply re-computes an indicator — both sets' rows surfaced, producing
-- DUPLICATE feature_id rows in the serving read path (and double-counting in
-- the compare view). The set view's own comment already promised
-- "most-recent succeeded result_set per (indicator_slug, scenario_id)", but
-- the implementation never enforced it.
--
-- Fix: keep only the most-recent succeeded result_set per
-- (indicator_slug, scenario_id), ranked by (completed_at, created_at, id).
-- scenario_id NULL (baseline) forms a single partition, so the latest
-- baseline set wins per slug. ``indicator_result_current_v`` reuses the
-- deduped set view rather than repeating the ranking. (Wrapping a view over a
-- window function makes DuckDB infer the view columns as nullable; that is a
-- harmless metadata change — the underlying values are never null — captured
-- in the committed schema baseline.)

CREATE OR REPLACE VIEW serving.indicator_result_set_v AS
SELECT * EXCLUDE (_dedup_rank)
FROM (
    SELECT
        rs.*,
        ROW_NUMBER() OVER (
            PARTITION BY rs.indicator_slug, rs.scenario_id
            ORDER BY rs.completed_at DESC NULLS LAST, rs.created_at DESC, rs.id DESC
        ) AS _dedup_rank
    FROM curated.indicator_result_set rs
    WHERE rs.status = 'succeeded'
)
WHERE _dedup_rank = 1;

-- Joins result rows to ONLY the most-recent succeeded result_set per
-- (indicator_slug, scenario_id) via the deduped set view, so the API reads at
-- most one row per (indicator_slug, scenario_id, feature_id).
CREATE OR REPLACE VIEW serving.indicator_result_current_v AS
SELECT
    r.feature_id,
    rs.indicator_slug,
    rs.id            AS result_set_id,
    rs.scenario_id,
    r.value_numeric,
    r.value_text,
    r.value_json,
    r.unit,
    r.quality_flag,
    r.computed_at
FROM curated.indicator_result r
JOIN serving.indicator_result_set_v rs ON rs.id = r.result_set_id
WHERE r.status = 'ok';
