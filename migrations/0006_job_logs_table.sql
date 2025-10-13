
CREATE TABLE IF NOT EXISTS job_logs (
    id VARCHAR PRIMARY KEY,      -- UUID for the log entry
    job_id VARCHAR,              -- Reference to jobs.id (no foreign key constraint)
    log_path VARCHAR,            -- Path to the log file on disk
    created_at TIMESTAMP         -- When the log was created
);
