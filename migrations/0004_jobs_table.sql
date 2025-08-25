-- 0004_jobs_table.sql
DROP TABLE IF EXISTS jobs;

CREATE TABLE jobs (
    id VARCHAR PRIMARY KEY,           -- UUID string
    indicator_id VARCHAR,             -- ID of the indicator being computed
    param_hash VARCHAR UNIQUE,        -- Hash of indicator_id + parameters + layers
    status VARCHAR,
    created_at TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR,
    outputs VARCHAR,                  -- JSON-encoded dict
    progress FLOAT,
    modified_at TIMESTAMP
);
