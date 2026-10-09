-- The byte count of the download a running task is waiting on, rewritten while
-- it lasts so the workflow panel can show how much has arrived. A one-to-one
-- extension table like task_run_performance: tasks that download nothing need
-- no row, and task_runs DDL is never rewritten.
CREATE TABLE task_run_downloads (
    task_run_id TEXT NOT NULL PRIMARY KEY
        REFERENCES task_runs(id) ON DELETE CASCADE,
    bytes_done  INTEGER NOT NULL,
    bytes_total INTEGER
) STRICT;
