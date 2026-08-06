-- Per-project DB — make indicator comparison reads travel-mode aware.
--
-- 0006/0007 carry network_mode on the result rows and the current-result view,
-- but the baseline-vs-scenario comparison view still joined only by
-- feature + indicator.
-- That can compare a walking baseline against a cycling scenario when both modes
-- coexist. Keep comparisons inside the same travel-mode run dimension.

CREATE OR REPLACE VIEW serving.indicator_result_compare_v AS
SELECT
    base.feature_id,
    base.indicator_slug,
    scen.scenario_id,
    scen.network_mode,
    base.value_numeric    AS baseline_value_numeric,
    scen.value_numeric    AS scenario_value_numeric,
    base.value_json       AS baseline_value_json,
    scen.value_json       AS scenario_value_json,
    (scen.value_numeric - base.value_numeric) AS delta_numeric
FROM serving.indicator_result_current_v base
JOIN serving.indicator_result_current_v scen
    ON  scen.feature_id     = base.feature_id
    AND scen.indicator_slug = base.indicator_slug
    AND scen.network_mode   = base.network_mode
    AND scen.scenario_id IS NOT NULL
WHERE base.scenario_id IS NULL;
