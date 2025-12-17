-- Migration 0008: Remove foreign key constraints from jobs and job_logs tables
-- This migration removes the foreign key constraints that were causing issues
-- with the separate databases setup.

-- Drop the job_logs table first (it has a foreign key to jobs)
DROP TABLE IF EXISTS job_logs;

-- Drop the jobs table
DROP TABLE IF EXISTS jobs;

-- Recreate jobs table without foreign key constraint
CREATE TABLE jobs (
    id VARCHAR PRIMARY KEY,           -- UUID string
    indicator_id VARCHAR NOT NULL,     -- ID of the indicator being computed
    param_hash VARCHAR NOT NULL UNIQUE, -- Hash of indicator_id + parameters + layers
    status VARCHAR NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    project_id UUID NOT NULL,         -- UUID of project (no foreign key constraint)
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR,
    outputs VARCHAR,                  -- JSON-encoded dict
    progress FLOAT,
    modified_at TIMESTAMP NOT NULL,
    CHECK (finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at)
);

-- Create indexes for faster queries
CREATE INDEX IF NOT EXISTS idx_jobs_project_id ON jobs(project_id);
CREATE INDEX IF NOT EXISTS idx_jobs_param_hash ON jobs(param_hash);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

-- Recreate job_logs table without foreign key constraint
CREATE TABLE job_logs (
    id VARCHAR PRIMARY KEY,      -- UUID for the log entry
    job_id VARCHAR,              -- Reference to jobs.id (no foreign key constraint)
    log_path VARCHAR,            -- Path to the log file on disk
    created_at TIMESTAMP         -- When the log was created
);
