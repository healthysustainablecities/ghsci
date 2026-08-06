-- Workflow persistence. See docs/adr/0003-server-owned-project-workflow.md §9.
--
-- Four execution levels, plus output state kept separate from execution history:
--
--   WorkflowRun -> PhaseRun -> TaskRun -> TaskAttempt
--   PhaseOutput / ProjectPhaseState / WorkflowEvent
--
-- The separation is the point. A phase run that succeeded stays succeeded
-- forever; whether its output is still *current* is a different question,
-- answered by project_phase_state, and answering it must never rewrite history.
--
-- Two schema rules are load-bearing and easy to undo by accident:
--
--   * scenario_key is NOT NULL and carries every uniqueness constraint. SQLite
--     treats NULLs as distinct in unique indexes, so hanging uniqueness off the
--     nullable scenario_id would let every baseline row look unique and the
--     one-active-workflow guarantee would silently not hold (ADR D15).
--   * There is no phase_runs.output_id and no task_runs.current_attempt_id.
--     Both would close a reference cycle. An executed phase's output is found
--     through the unique phase_outputs.phase_run_id, and the current attempt is
--     the composite key (task_run_id, current_attempt_number) (ADR D13).

-- --------------------------------------------------------------------
-- workflow_runs — one durable user request
-- --------------------------------------------------------------------

CREATE TABLE workflow_runs (
    id                       TEXT NOT NULL PRIMARY KEY,
    project_id               TEXT NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    scenario_id              TEXT,
    scenario_key             TEXT NOT NULL
        CHECK (scenario_key = COALESCE(scenario_id, '')),

    scope                    TEXT NOT NULL
        CHECK (scope IN ('required', 'phase_only', 'through_descendants')),
    start_phase              TEXT,
    target_phase             TEXT NOT NULL,
    recompute_policy         TEXT NOT NULL DEFAULT 'if_changed'
        CHECK (recompute_policy IN ('if_changed', 'always')),
    source_update_mode       TEXT NOT NULL DEFAULT 'use_available'
        CHECK (source_update_mode IN (
            'use_available', 'check_for_updates', 'force_redownload'
        )),
    source_preflight_completed INTEGER NOT NULL DEFAULT 0
        CHECK (source_preflight_completed IN (0, 1)),
    stop_after_phase         INTEGER NOT NULL DEFAULT 0
        CHECK (stop_after_phase IN (0, 1)),

    status                   TEXT NOT NULL CHECK (status IN (
        'pending', 'running', 'succeeded', 'failed', 'cancelling', 'cancelled'
    )),

    config_snapshot_id       TEXT
        REFERENCES project_config_snapshot(id) ON DELETE RESTRICT,
    -- The COMPLETE canonical definition, not only its hash. A hash can prove a
    -- registry has not drifted; it cannot tell a resumed workflow which phases
    -- it planned. Durable execution needs the latter.
    workflow_definition_json TEXT NOT NULL,
    workflow_definition_hash TEXT NOT NULL,

    idempotency_key          TEXT,
    request_fingerprint      TEXT,

    -- Monotonic allocator for workflow_events.sequence. Gaps are legal (ADR
    -- D16): a rolled-back transaction burns a number, and requiring
    -- gaplessness would make every event write a retry loop for no benefit.
    next_event_sequence      INTEGER NOT NULL DEFAULT 1,

    -- Advancement claim (ADR D8). Task-level compare-and-set does NOT prevent
    -- two concurrent completion signals from each selecting and launching the
    -- same next phase; only a claim on the workflow itself does.
    advance_token            TEXT,
    advance_boot_id          TEXT,
    advance_claimed_at       TEXT,

    created_by               TEXT NOT NULL,
    code_version             TEXT NOT NULL,
    trace_context            TEXT,
    created_at               TEXT NOT NULL,
    started_at               TEXT,
    completed_at             TEXT,
    error                    TEXT
) STRICT;

-- A structural invariant, not a read-before-write convention: one active
-- workflow per project and scenario.
CREATE UNIQUE INDEX ux_active_project_workflow
    ON workflow_runs (project_id, scenario_key)
    WHERE status IN ('pending', 'running', 'cancelling');

-- Durable idempotency, replacing the in-memory dict that did not survive a
-- restart and was wired into exactly one route.
CREATE UNIQUE INDEX ux_workflow_idempotency
    ON workflow_runs (project_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX ix_workflow_runs_project
    ON workflow_runs (project_id, created_at DESC);

-- Startup reconciliation scans for claims held by a dead process.
CREATE INDEX ix_workflow_runs_claimed
    ON workflow_runs (advance_boot_id) WHERE advance_token IS NOT NULL;

-- --------------------------------------------------------------------
-- phase_runs — a planned workflow step AND its execution record
-- --------------------------------------------------------------------

CREATE TABLE phase_runs (
    id                       TEXT NOT NULL PRIMARY KEY,
    workflow_run_id          TEXT NOT NULL
        REFERENCES workflow_runs(id) ON DELETE CASCADE,
    phase_key                TEXT NOT NULL,
    phase_version            INTEGER NOT NULL,
    position                 INTEGER NOT NULL,

    -- No 'partial_success' and no 'reused' (ADR D6). Optional-task failures are
    -- warnings on a succeeded phase; reuse is succeeded with reused_output_id
    -- set. Keeping the terminal set closed means no consumer has to handle a
    -- fourth success-ish value.
    status                   TEXT NOT NULL CHECK (status IN (
        'pending', 'blocked', 'ready', 'running', 'cancelling',
        'succeeded', 'failed', 'cancelled', 'skipped', 'unavailable'
    )),

    -- Desired is what the request implies; actual is what was stamped when the
    -- phase was planned. Historical fingerprints are never recomputed, which is
    -- the defect this replaces: freshness used to be re-derived from a config
    -- snapshot with whatever code happened to be reading it.
    desired_input_fingerprint TEXT,
    actual_input_fingerprint  TEXT,
    generation               INTEGER,
    reused_output_id         TEXT
        REFERENCES phase_outputs(id) ON DELETE RESTRICT,

    publication_status       TEXT NOT NULL DEFAULT 'not_required'
        CHECK (publication_status IN (
            'not_required', 'pending', 'marker_committed', 'published', 'failed'
        )),
    publication_attempts     INTEGER NOT NULL DEFAULT 0
        CHECK (publication_attempts >= 0),
    relaunch_attempts        INTEGER NOT NULL DEFAULT 0
        CHECK (relaunch_attempts >= 0),
    artifact_manifest_json   TEXT,

    warning_count            INTEGER NOT NULL DEFAULT 0 CHECK (warning_count >= 0),
    warning_summary_json     TEXT,

    started_at               TEXT,
    completed_at             TEXT,
    error                    TEXT,
    created_at               TEXT NOT NULL,

    UNIQUE (workflow_run_id, phase_key),
    UNIQUE (workflow_run_id, position)
) STRICT;

CREATE INDEX ix_phase_runs_workflow ON phase_runs (workflow_run_id, position);

-- The reconciler scans for publication left unresolved by a crash between the
-- project marker and the control-plane commit.
CREATE INDEX ix_phase_runs_unresolved_publication
    ON phase_runs (publication_status)
    WHERE publication_status IN ('pending', 'marker_committed');

-- --------------------------------------------------------------------
-- task_runs — one logical task in a persisted phase DAG
-- --------------------------------------------------------------------

CREATE TABLE task_runs (
    id                       TEXT NOT NULL PRIMARY KEY,
    phase_run_id             TEXT NOT NULL
        REFERENCES phase_runs(id) ON DELETE CASCADE,
    task_key                 TEXT NOT NULL,
    task_kind                TEXT NOT NULL,
    node_ref                 TEXT NOT NULL,

    -- The phase-completion contract (ADR D6): a phase succeeds when every
    -- REQUIRED task succeeded and the output validator passed. Finishes the
    -- per-task is_critical slice the orchestrator reserved and never built.
    required                 INTEGER NOT NULL CHECK (required IN (0, 1)),

    status                   TEXT NOT NULL CHECK (status IN (
        'pending', 'blocked', 'ready', 'running', 'waiting_retry',
        'succeeded', 'failed', 'skipped', 'cancelling', 'cancelled'
    )),

    retry_policy_json        TEXT,
    -- NOT a current_attempt_id foreign key: that would close a cycle with
    -- task_attempts. The current attempt is (task_run_id, current_attempt_number)
    -- against ux_task_attempt_number, so the claim needs no pointer back-fill.
    current_attempt_number   INTEGER NOT NULL DEFAULT 0
        CHECK (current_attempt_number >= 0),
    next_attempt_at          TEXT,

    -- The cross-database application-level reference to whatever canonical
    -- record this task produced in the project DuckDB.
    canonical_output_reference TEXT,

    started_at               TEXT,
    completed_at             TEXT,
    error                    TEXT,
    created_at               TEXT NOT NULL,

    UNIQUE (phase_run_id, task_key)
) STRICT;

CREATE INDEX ix_task_runs_phase ON task_runs (phase_run_id, status);

-- The retry reconciler promotes tasks whose backoff has elapsed.
CREATE INDEX ix_task_runs_retry_due
    ON task_runs (next_attempt_at)
    WHERE status = 'waiting_retry';

-- --------------------------------------------------------------------
-- task_dependencies — the persisted DAG, authoritative
-- --------------------------------------------------------------------
--
-- A normalized edge table, not a JSON column. The previous schema had
-- tasks.depends_on_task_ids written at plan time and never read back: the
-- scheduler rebuilt the graph from the live registry at dispatch, so a resumed
-- workflow would silently pick up a newer registry's edges. Recovery reads
-- these rows and only these rows.

CREATE TABLE task_dependencies (
    task_run_id            TEXT NOT NULL
        REFERENCES task_runs(id) ON DELETE CASCADE,
    depends_on_task_run_id TEXT NOT NULL
        REFERENCES task_runs(id) ON DELETE CASCADE,
    PRIMARY KEY (task_run_id, depends_on_task_run_id),
    CHECK (task_run_id <> depends_on_task_run_id)
) STRICT;

-- Frontier computation walks edges in both directions: dependents of a task
-- that just succeeded, and dependencies of a task being considered for ready.
CREATE INDEX ix_task_dependencies_reverse
    ON task_dependencies (depends_on_task_run_id, task_run_id);

-- --------------------------------------------------------------------
-- task_attempts — one physical execution attempt
-- --------------------------------------------------------------------

CREATE TABLE task_attempts (
    id                   TEXT NOT NULL PRIMARY KEY,
    task_run_id          TEXT NOT NULL
        REFERENCES task_runs(id) ON DELETE CASCADE,
    attempt_number       INTEGER NOT NULL CHECK (attempt_number >= 1),

    -- A completion event is applied only when its token matches the task's
    -- current attempt. The worker reader thread can deliver a TaskComplete for
    -- an attempt that has already been superseded.
    execution_token      TEXT NOT NULL,
    -- Which API process owned this attempt. Startup reconciliation marks
    -- attempts from an earlier boot as interrupted rather than failing every
    -- non-terminal row blindly, which is what the old orphan sweep did.
    process_boot_id      TEXT NOT NULL,
    worker_pid           INTEGER,

    status               TEXT NOT NULL CHECK (status IN (
        'starting', 'running', 'succeeded', 'failed',
        'interrupted', 'timed_out', 'cancelled'
    )),
    heartbeat_at         TEXT,
    started_at           TEXT,
    completed_at         TEXT,
    error                TEXT,
    diagnostics_log_uri  TEXT,

    UNIQUE (task_run_id, attempt_number)
) STRICT;

CREATE INDEX ix_task_attempts_boot
    ON task_attempts (process_boot_id)
    WHERE status IN ('starting', 'running');

-- --------------------------------------------------------------------
-- phase_outputs — immutable published checkpoints
-- --------------------------------------------------------------------

CREATE TABLE phase_outputs (
    id                       TEXT NOT NULL PRIMARY KEY,
    project_id               TEXT NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    scenario_id              TEXT,
    scenario_key             TEXT NOT NULL
        CHECK (scenario_key = COALESCE(scenario_id, '')),
    phase_key                TEXT NOT NULL,
    phase_version            INTEGER NOT NULL,
    generation               INTEGER NOT NULL CHECK (generation >= 1),
    phase_run_id             TEXT NOT NULL
        REFERENCES phase_runs(id) ON DELETE RESTRICT,

    input_fingerprint        TEXT NOT NULL,
    semantic_fingerprint     TEXT,
    upstream_output_ids_json TEXT NOT NULL,
    artifact_manifest_json   TEXT,
    validation_result_json   TEXT,
    created_at               TEXT NOT NULL
) STRICT;

CREATE UNIQUE INDEX ux_phase_output_generation
    ON phase_outputs (project_id, scenario_key, phase_key, generation);

-- One output per phase run: publication is idempotent, so a reconciler that
-- finds a marker and retries the control-plane commit cannot mint a second.
CREATE UNIQUE INDEX ux_phase_output_phase_run ON phase_outputs (phase_run_id);

CREATE INDEX ix_phase_outputs_current_lookup
    ON phase_outputs (project_id, scenario_key, phase_key, generation DESC);

-- --------------------------------------------------------------------
-- project_phase_state — the current-output projection
-- --------------------------------------------------------------------
--
-- Freshness lives here and nowhere else. Historical phase_runs and
-- phase_outputs rows are never rewritten to represent staleness.

CREATE TABLE project_phase_state (
    project_id               TEXT NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE,
    scenario_key             TEXT NOT NULL,
    phase_key                TEXT NOT NULL,

    current_output_id        TEXT NOT NULL
        REFERENCES phase_outputs(id) ON DELETE RESTRICT,
    generation               INTEGER NOT NULL,
    input_fingerprint        TEXT NOT NULL,

    -- Staleness is a serving decision, not artifact deletion. It is set when
    -- an upstream generation changes, when desired inputs change, or while a
    -- same-input upstream refresh is in flight. The latter is reversible and
    -- is tracked in workflow_phase_invalidations below.
    stale_since              TEXT,
    invalidated_by_output_id TEXT
        REFERENCES phase_outputs(id) ON DELETE RESTRICT,
    invalidation_reason      TEXT,
    updated_at               TEXT NOT NULL,

    PRIMARY KEY (project_id, scenario_key, phase_key),
    CHECK ((stale_since IS NULL) = (invalidated_by_output_id IS NULL))
) STRICT;

-- A workflow-scoped invalidation is a reversible admission-time safety lock.
-- It prevents dependent results from being served while their upstream phase
-- is being recomputed, without deleting the last published generation. A
-- successful publication converts staleness to output-owned provenance; a
-- failed same-input attempt removes this row and restores the serving pointer.
CREATE TABLE workflow_phase_invalidations (
    project_id      TEXT NOT NULL,
    scenario_key    TEXT NOT NULL,
    phase_key       TEXT NOT NULL,
    workflow_run_id TEXT NOT NULL
        REFERENCES workflow_runs(id) ON DELETE CASCADE,
    created_at      TEXT NOT NULL,

    PRIMARY KEY (project_id, scenario_key, phase_key),
    FOREIGN KEY (project_id, scenario_key, phase_key)
        REFERENCES project_phase_state(project_id, scenario_key, phase_key)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX ix_workflow_phase_invalidations_run
    ON workflow_phase_invalidations (workflow_run_id);

-- --------------------------------------------------------------------
-- workflow_events — durable, the source of truth for SSE
-- --------------------------------------------------------------------
--
-- The in-memory bus drops events on queue overflow, so it carries wake-up
-- notifications only; every payload is read from here.

CREATE TABLE workflow_events (
    workflow_run_id TEXT    NOT NULL
        REFERENCES workflow_runs(id) ON DELETE CASCADE,
    sequence        INTEGER NOT NULL CHECK (sequence >= 1),
    phase_run_id    TEXT
        REFERENCES phase_runs(id) ON DELETE CASCADE,
    task_run_id     TEXT
        REFERENCES task_runs(id) ON DELETE CASCADE,
    event_type      TEXT    NOT NULL,
    payload_json    TEXT    NOT NULL,
    created_at      TEXT    NOT NULL,

    PRIMARY KEY (workflow_run_id, sequence)
) STRICT;
