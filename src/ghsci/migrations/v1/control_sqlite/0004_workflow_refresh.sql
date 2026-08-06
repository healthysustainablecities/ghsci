-- Source-refresh intent rides the workflow now that the legacy
-- POST /data-preparation/run?refresh=true route is gone.
--
-- Deliberately NOT part of the identity/planning fingerprint: a refresh
-- re-fetches the same declared sources, so it must not change the published
-- input fingerprint — otherwise every later non-refresh run would read stale.
-- It only reaches the executor (LoaderRunner cache bypass, population
-- force_refetch).

ALTER TABLE workflow_runs ADD COLUMN force_refresh INTEGER NOT NULL DEFAULT 0 CHECK (force_refresh IN (0, 1));
