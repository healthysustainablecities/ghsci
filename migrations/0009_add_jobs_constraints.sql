-- Migration 0009: Add NOT NULL constraints and CHECK constraints to jobs table
-- This migration adds constraints that were added to migration 0008 after it was already applied
-- Note: DuckDB requires recreating the table to add NOT NULL constraints to existing columns

-- Step 1: Ensure all existing rows have required values (fill NULLs with defaults)
UPDATE jobs SET
    indicator_id = COALESCE(indicator_id, 'unknown')
WHERE indicator_id IS NULL;

UPDATE jobs SET
    param_hash = COALESCE(param_hash, 'unknown_' || id)
WHERE param_hash IS NULL;

UPDATE jobs SET
    status = COALESCE(status, 'queued')
WHERE status IS NULL;

UPDATE jobs SET
    project_id = COALESCE(project_id, '00000000-0000-0000-0000-000000000000'::UUID)
WHERE project_id IS NULL;

UPDATE jobs SET
    created_at = COALESCE(created_at, CURRENT_TIMESTAMP)
WHERE created_at IS NULL;

UPDATE jobs SET
    modified_at = COALESCE(modified_at, CURRENT_TIMESTAMP)
WHERE modified_at IS NULL;

-- Step 2: Recreate the table with all constraints
-- First create new table with constraints
CREATE TABLE jobs_new (
    id VARCHAR PRIMARY KEY,
    indicator_id VARCHAR NOT NULL,
    param_hash VARCHAR NOT NULL UNIQUE,
    status VARCHAR NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    project_id UUID NOT NULL,
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR,
    outputs VARCHAR,
    progress FLOAT,
    modified_at TIMESTAMP NOT NULL,
    CHECK (finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at)
);

-- Step 3: Copy data from old table to new table
INSERT INTO jobs_new
SELECT
    id,
    indicator_id,
    param_hash,
    status,
    project_id,
    created_at,
    started_at,
    finished_at,
    error,
    outputs,
    progress,
    modified_at
FROM jobs;

-- Step 4: Drop old table and rename new table
DROP TABLE jobs;
ALTER TABLE jobs_new RENAME TO jobs;

-- Step 5: Recreate indexes
CREATE INDEX IF NOT EXISTS idx_jobs_project_id ON jobs(project_id);
CREATE INDEX IF NOT EXISTS idx_jobs_param_hash ON jobs(param_hash);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
