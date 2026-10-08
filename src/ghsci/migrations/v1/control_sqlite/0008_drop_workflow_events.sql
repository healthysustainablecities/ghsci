-- Drop the workflow event log (ADR 0003 D16/D17, amended 2026-10-08).
--
-- `workflow_events` was written for an SSE stream to replay, and that stream
-- was never served: progress is polled from the workflow, phase and task rows.
-- Nothing has read the table since, so every append was a write nobody read.
-- Its rows only restated status changes those rows already hold.
--
-- `workflow_runs.next_event_sequence` was the table's sequence allocator and
-- goes with it. It has no index, constraint, view or trigger, so SQLite's
-- ALTER TABLE ... DROP COLUMN (3.35+) can remove it in place.
--
-- FROZEN FROM MERGE, like every applied migration: a correction is 0009.

DROP TABLE workflow_events;

ALTER TABLE workflow_runs DROP COLUMN next_event_sequence;
