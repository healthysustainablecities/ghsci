-- 0004_jobs_table.sql
DROP TABLE IF EXISTS jobs;

CREATE TABLE jobs (
    id VARCHAR PRIMARY KEY,           -- UUID string
    param_hash VARCHAR UNIQUE,        -- Hash of indicator_id + parameters + layers
    status VARCHAR,
    created_at TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR,
    notes VARCHAR,                    -- JSON-encoded list
    outputs VARCHAR,                  -- JSON-encoded dict
    progress FLOAT,
    modified_at TIMESTAMP
);
