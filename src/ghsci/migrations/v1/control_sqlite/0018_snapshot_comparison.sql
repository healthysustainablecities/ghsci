-- The comparison a hidden project is run for (ADR 0034): "<older snapshot>_<newer
-- snapshot>". NULL for a snapshot run again for itself. A comparison runs one or two,
-- and is settled once all of them ended.
ALTER TABLE projects ADD COLUMN rerun_for_comparison TEXT;
