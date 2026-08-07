-- Durable, versioned per-task performance telemetry. A one-to-one extension
-- table preserves the clean-start baseline: historical task_runs DDL is never
-- rewritten, and tasks without measurements need no placeholder row.
CREATE TABLE task_run_performance (
    task_run_id      TEXT NOT NULL PRIMARY KEY
        REFERENCES task_runs(id) ON DELETE CASCADE,
    performance_json TEXT NOT NULL
) STRICT;
