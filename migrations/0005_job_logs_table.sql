DROP TABLE IF EXISTS job_logs;

CREATE TABLE job_logs (
    id VARCHAR PRIMARY KEY,      -- UUID for the log entry
    job_id VARCHAR,              -- Foreign key to jobs.id
    log_path VARCHAR,            -- Path to the log file on disk
    created_at TIMESTAMP,        -- When the log was created
    FOREIGN KEY (job_id) REFERENCES jobs(id)
);
