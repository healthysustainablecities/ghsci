-- Add JSON context column to jobs table for region/CRS snapshots
BEGIN TRANSACTION;

ALTER TABLE jobs ADD COLUMN context VARCHAR;

COMMIT;
