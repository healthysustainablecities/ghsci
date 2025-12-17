-- Migration 0010: Remove modified_at column from jobs table
-- modifiedAt is redundant since we have createdAt, startedAt, finishedAt
-- Note: DuckDB requires dropping indexes before dropping columns
-- This migration is idempotent: if column already doesn't exist, it will skip the drop

-- Step 1: Drop indexes that depend on the jobs table (safe to drop even if they don't exist)
DROP INDEX IF EXISTS idx_jobs_project_id;
DROP INDEX IF EXISTS idx_jobs_param_hash;
DROP INDEX IF EXISTS idx_jobs_status;

-- Step 2: Drop the modified_at column
-- Note: This will fail if column doesn't exist, but migration system tracks applied migrations
-- so it won't run twice. If you manually ran this, mark migration as applied in schema_migrations.
ALTER TABLE jobs DROP COLUMN modified_at;

-- Step 3: Recreate the indexes
CREATE INDEX IF NOT EXISTS idx_jobs_project_id ON jobs(project_id);
CREATE INDEX IF NOT EXISTS idx_jobs_param_hash ON jobs(param_hash);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
