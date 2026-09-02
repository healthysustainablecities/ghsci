-- 0013 — drop catalog.dataset_preset (forward re-expression of #293).
--
-- #293 removed this table by editing the applied 0001 baseline in place,
-- which bricked every database stamped before the edit. The baseline is
-- restored byte-for-byte; this migration carries the same schema change
-- forward the legal way. IF EXISTS so databases created inside the edited
-- window (which never had the table) still apply cleanly once re-stamped.
--
-- The other half of #293 — narrowing the runs.kind CHECK to the two kinds
-- any code path produces — is deliberately NOT re-expressed: DuckDB cannot
-- ALTER a CHECK constraint (a table rebuild of the orchestration store is
-- pure risk for zero behavior), so the broad constraint stands and the
-- Python-side RunKind validation remains the effective narrowing.

DROP TABLE IF EXISTS catalog.dataset_preset;
