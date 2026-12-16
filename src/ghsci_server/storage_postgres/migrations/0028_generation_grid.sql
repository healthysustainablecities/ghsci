-- 0028 — the grid the project had when a generation was published (ADR 0028): a run
-- that fails in part keeps what is served only when that is of the current grid.
ALTER TABLE @curated@.indicator_result_generation ADD COLUMN grid_digest TEXT;
