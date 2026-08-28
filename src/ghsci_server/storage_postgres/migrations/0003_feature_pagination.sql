-- Pagination index for curated.feature, replacing the index it strictly extends.
--
-- [PG] Every list_current_features page — and the keyset cursor built on it —
-- filters (project_id, type_slug, is_current) and orders by (created_at, id).
-- Without a supporting index that is a parallel scan of every current row plus
-- a top-N sort PER PAGE (measured 15.8 ms over 200k features); with it, an
-- Index Only Scan in output order (0.10 ms). Equality columns lead, the sort
-- key follows, so the planner walks the index instead of sorting.
--
-- ix_feature_current_type was (project_id, type_slug) WHERE is_current — a
-- strict prefix of this index under the same predicate, so every scan it
-- served is served here. Dropped rather than kept: a redundant-prefix index on
-- the largest table is pure write amplification.

CREATE INDEX ix_feature_current_page
    ON @curated@.feature (project_id, type_slug, created_at, id)
    WHERE is_current;

DROP INDEX @curated@.ix_feature_current_type;
