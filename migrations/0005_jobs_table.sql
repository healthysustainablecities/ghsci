-- 0004_jobs_table.sql

CREATE TABLE IF NOT EXISTS jobs (
    id VARCHAR PRIMARY KEY,           -- UUID string
    indicator_id VARCHAR,             -- ID of the indicator being computed
    param_hash VARCHAR UNIQUE,        -- Hash of indicator_id + parameters + layers
    status VARCHAR,
    project_id UUID,                  -- UUID of project (no foreign key constraint)
    created_at TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR,
    outputs VARCHAR,                  -- JSON-encoded dict
    progress FLOAT,
    modified_at TIMESTAMP
);

-- Create index for faster filtering by project
CREATE INDEX IF NOT EXISTS idx_jobs_project_id ON jobs(project_id);
