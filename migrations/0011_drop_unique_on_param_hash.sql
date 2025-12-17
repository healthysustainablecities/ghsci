-- Drop UNIQUE on param_hash by recreating table; add composite index for lookups
-- DuckDB does not support procedural DO blocks; keep this as plain SQL

BEGIN TRANSACTION;

-- Create new table without UNIQUE(param_hash)
CREATE TABLE jobs_new (
  id VARCHAR PRIMARY KEY,
  indicator_id VARCHAR NOT NULL,
  param_hash VARCHAR NOT NULL,
  status VARCHAR NOT NULL CHECK (status IN ('queued','running','completed','failed','cancelled')),
  project_id UUID NOT NULL,
  created_at TIMESTAMP NOT NULL,
  started_at TIMESTAMP,
  finished_at TIMESTAMP,
  error VARCHAR,
  outputs VARCHAR,
  progress FLOAT,
  CHECK (finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at)
);

-- Copy data from existing jobs table
INSERT INTO jobs_new
SELECT id, indicator_id, param_hash, status, project_id, created_at,
       started_at, finished_at, error, outputs, progress
FROM jobs;

-- Swap tables
DROP TABLE jobs;
ALTER TABLE jobs_new RENAME TO jobs;

-- Indexes for performance
CREATE INDEX IF NOT EXISTS idx_jobs_project_id ON jobs(project_id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_hash ON jobs(project_id, indicator_id, param_hash);

COMMIT;
