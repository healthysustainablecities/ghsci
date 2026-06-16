-- Per-project DB — travel-mode dimension on indicator result sets.
--
-- Slice 2a: a project apply builds ONE street network (the configured
-- ``street_network.profile`` — walking / cycling / driving). Re-applying the
-- same project under a different profile must produce a PARALLEL set of
-- results, not retire-and-replace the prior mode's. ``network_mode`` is the
-- run-context dimension that lets walk/bike/car results coexist and be
-- compared — the exact shape of the existing ``scenario_id`` dimension.
--
-- It lives on ``indicator_result_set`` (the run), NOT on per-feature
-- ``indicator_result`` rows (which inherit it via ``result_set_id``), mirroring
-- how ``scenario_id`` is modelled. It joins the dedup/uniqueness key and the
-- serving partitions alongside ``scenario_id``.

ALTER TABLE curated.indicator_result_set ADD COLUMN network_mode TEXT;

-- Pre-2a result sets were all walking (the only mode that existed). NB: their
-- stored ``input_fingerprint`` was computed before ``network_mode`` joined the
-- fingerprint payload, so the first post-migration walking re-apply recomputes
-- once (new fingerprint ≠ stored) — expected and harmless for a pre-production
-- system; thereafter the dup-guard is stable.
UPDATE curated.indicator_result_set SET network_mode = 'walking'
WHERE network_mode IS NULL;

-- A pre-index-free schema may have created this ART index. Drop it and do NOT
-- recreate it: DuckDB 1.5.2 ART index maintenance fatal-aborts on mutable
-- curated tables during re-apply churn (see migration 0006). The duplicate-run
-- guard stays repository-level; network_mode still joins the in-app dedup key.
DROP INDEX IF EXISTS ix_result_set_slug_fingerprint;

-- Serving dedup must partition by network_mode too, so the latest succeeded
-- set per (slug, scenario, mode) is current — otherwise a cycling re-apply
-- would supersede the walking baseline in the current read view.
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

-- Project network_mode through the current-results read view so the serving
-- layer / API can return + filter results by travel mode.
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
