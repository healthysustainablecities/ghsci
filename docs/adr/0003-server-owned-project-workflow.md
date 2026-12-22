# 3. Server-owned project workflow on a SQLite control plane

- **Status:** Accepted (P0 gate) — 2026-08-01
- **Date:** 2026-08-01
- **Deciders:** Rossano (owner), workflow architecture review (five rounds)
- **Supersedes:** browser-owned phase chaining; the global orchestration DuckDB;
  the `runs` / `tasks` global tables
- **Note:** Superseded in part by [ADR 0026](0026-control-plane-owns-projects.md): projects, drafts and snapshots now live in the control plane, and the global `runs`/`tasks` ledger is gone.
- **Implements:** the P0 milestone of the server-owned workflow plan

## Context

GHSCI runs a project in phases — data preparation, then indicator computation,
then (eventually) report generation. Today the **browser** owns the sequence.
`svelte/src/routes/projects/[project_id]/analysis/+page.svelte:236,245,284-292`
arms `awaitingCompute` and `chainRemaining = 1`, polls `GET /runs/{id}` every
1500 ms, and fires a second `POST /analysis/run` from an `$effect` when the first
run reports terminal. The page's own comment (`:231-235`) states the problem:

> the client is the wrong owner and this is deliberately the small fix. Close the
> tab between the two runs and the project is stranded half-built with no one to
> resume it.

Two further defects compound it:

- **Restart destroys in-flight work.** `reconcile_orphaned()` is a blanket
  `UPDATE ... WHERE status IN ('pending','running')` with no predicate on project,
  host or age (`storage/duckdb/run.py:212-221`, `task.py:171-179`), executed on
  every `create_app` (`api/app.py:232-244`). There is no resume; it is deferred in
  a code comment at `orchestration/orchestrator.py:30-32`.
- **Freshness is recomputed, not recorded.** `api/analysis_state.py:453-475`
  re-derives a historical run's fingerprint from its config snapshot using
  *today's* code. Its own docstring admits that editing `compute_fingerprints`
  re-labels all history.

A phase takes ~15 minutes on a city-sized region. Correctness that depends on an
open tab is not correctness.

## Decision drivers

1. No correctness property may depend on the browser being open.
2. Restart must resume the persisted incomplete frontier, not fail it.
3. Successful committed work must not be re-run merely because a signal was lost.
4. The deployment target is unchanged: one machine, one Python process, no extra
   services to install (`12_ORCHESTRATION.md:28-38`).
5. Freshness must be a recorded fact, not a recomputation whose meaning drifts
   with the code that reads it.
6. Adding a phase must not require scheduler changes.

## Considered options

**(a) Adopt a durable-execution engine (Temporal, Hatchet, Prefect, DBOS).**
Temporal/Hatchet/Prefect-server all require standing services, which
`12_ORCHESTRATION.md:30-32` rules out for a tool shipped to academic users on
laptops. DBOS Transact is genuinely serviceless — a library whose Python system
database supports SQLite — but it brings SQLAlchemy and Alembic into a repository
that deliberately has neither, and it would own a second execution ledger beside
the one the UI and lineage already read. **Rejected for now**, with an explicit
upgrade trigger: a second API process or a worker fleet. At that point the
single-writer and single-dispatch-thread assumptions below break, and the correct
move is PostgreSQL with leases and fencing, or DBOS.

**(b) Add a workflow parent over the existing `runs`/`tasks` tables.** Smallest
diff. Rejected because the existing tables cannot carry the required semantics
without becoming the new tables anyway: `tasks.attempt` is a defaulted column that
nothing writes, `tasks.depends_on_task_ids` is written but never read back, and
`runs` has no notion of publication, generation or freshness. Renaming and
extending them in place would produce the same schema with worse names and a
migration ladder.

**(c) A fresh SQLite control plane with first-class workflow tables, reusing the
existing execution runtimes.** **Chosen.**

## Decision

### D1 — Two databases, one boundary

```text
SQLite global control plane   What should execute, what is running, what is current
DuckDB per project            What spatial data, results and artifacts were produced
```

SQLite owns: projects, configuration drafts and snapshots, workflow definitions,
workflow runs, phase runs, task runs and dependencies, task attempts,
phase-output pointers, freshness and invalidation, workflow events, incidents,
idempotency. Each project DuckDB keeps its spatial and analytical data and gains a
phase-publication marker.

The motivating cost of DuckDB as a control plane is **schema evolution**, not
concurrency. Before the authorised clean-baseline consolidation, widening one
CHECK constraint required repeated `CREATE TABLE AS SELECT` → `DROP` → `RENAME`
rebuilds of `runs`, including a follow-up repair for an FK source altered by a
rename. A workflow control plane changes its status enums repeatedly. Secondary
gains: partial unique indexes make
one-active-workflow a database invariant; `sqlite3` is stdlib; and the global
connection stops running `INSTALL spatial; LOAD spatial;`
(`storage/duckdb/connection.py:183-187`) for a database with no geometry.

The migration was tractable because the schema used no sequences, ENUMs,
LIST/STRUCT/MAP/ARRAY, TIMESTAMPTZ, macros, QUALIFY or window functions. The
remaining DuckDB-specific UUID and JSON types map to canonical SQLite TEXT.

Connection configuration, every connection:

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA busy_timeout = 5000;
```

`synchronous = NORMAL` may be evaluated later against benchmarks; `FULL` is the
safer initial default for a control plane. Only `storage/sqlite` may import
`sqlite3`, enforced by a ruff `TID251` rule mirroring the existing DuckDB ban.

### D2 — Foreign keys are declared, because the reason they were dropped expires

The legacy DuckDB control schema has almost no foreign keys, and that was not an
oversight: DuckDB blocks status updates on rows referenced by foreign keys. The
executor transitions `runs.status` after inserting child `tasks`, so that
relationship remains application-enforced until the legacy store is removed.

The same cause dropped `indicator_result.feature_id` in project migration `0006`.
SQLite has no such limitation. Real foreign keys with explicit delete behavior are
therefore a **gain from the swap**, and this note exists so that nobody
re-derives the ban from the old code.

### D3 — Clean start, no migration

Authorised by the owner: existing global contents need no migration, run/task
history may be discarded, project analytical databases may be rebuilt. Therefore
**no DuckDB-to-SQLite copy tooling is built.** The new SQLite migration ledger
begins at zero; the old DuckDB ledger is not copied.

Consequence, stated plainly: **there is no valid intermediate "SQLite but old
workflow" deployment.** The SQLite baseline omits `runs` and `tasks`, and the
current application cannot operate without those repositories. P1–P7 are
development milestones; the first deployment is the coordinated P8 release.

### D4 — Reuse the execution runtimes, replace the execution ledger

Keep the data-preparation subprocess, its DuckDB exclusive-writer-lock handoff,
its parent-death pipe watchdog, its process-group cancellation, and the in-process
indicator worker and planner. Replace the ledger they write to.

`runs` and `tasks` become `phase_runs` and `task_runs`. Blast radius: 23 modules
outside `storage/` touch the run/task repositories, heaviest
`orchestration/worker_adapters.py` (19 references), `orchestration/orchestrator.py`
(18), `api/routes/runs.py` (17). Readers of `runs.kind` that become
`phase_runs.phase_key`: `api/analysis_state.py:88-89,229,244,415`,
`api/builtin_examples.py:132`, `api/routes/indicators.py:264`,
`api/run_launcher.py:120`, `api/routes/layers.py`, `orchestration/worker_ipc.py:57`.

### D5 — Persisted task edges are authoritative

Today the indicator scheduler rebuilds its graph at dispatch time:
`orchestrator.py:647-649` feeds `graphlib.TopologicalSorter` from
`result_dependency_slugs(slug) & run_slugs`, a live **registry** lookup.
`tasks.depends_on_task_ids` is written at plan time and never read back.

A resumed workflow must therefore never re-derive dependencies from the current
registry. Edges live in a normalized `task_dependencies` table, inserted when the
phase is planned, and the execution frontier is always computed from persisted
rows. There is no JSON edge column.

### D6 — Phase success is an output contract, not a status flavour

`task_runs.required` (an integer flag) distinguishes required from optional tasks.
Phase completion:

```text
succeeded   every required task succeeded AND the output validator passed
failed      a required task permanently failed OR output validation failed
```

There is **no `partial_success` phase status.** Optional-task failures are data:
`phase_runs.warning_count` and `warning_summary_json`, surfaced as
*"Data preparation — Succeeded with 1 warning · Optional GTFS source could not be
loaded"*. Reuse is data too: a phase that reused a valid output is `succeeded`
with `reused_output_id IS NOT NULL`; there is no `reused` status. This keeps the
terminal set closed so no consumer must handle a fourth success-ish value.

`required` finishes a slice the codebase already reserved — `orchestrator.py:32`
lists *"Per-task `is_critical` (slice 4 alongside resume drills)"*, `:558` marks
the placeholder, and `12_ORCHESTRATION.md:449` specifies that DAG construction
records criticality per task.

### D7 — Compare-and-set is the only ownership mechanism

A process-wide Python lock is not a correctness mechanism. `_GLOBAL_LOCK`
(`storage/duckdb/transactions.py:41`) serializes individual statements, but the
racing parties race across read-then-write sequences: `worker_runner.py:189-191`
starts a daemon reader thread per worker whose `_run` → `apply_event` writes
run/task state, concurrently with FastAPI request threads and the orchestrator
dispatch thread (`run_launcher.py:174`).

Every ownership transition is therefore a conditional UPDATE whose row count
decides the winner — task start, phase start, phase publication, workflow
advancement, workflow completion, cancellation.

### D8 — Workflow advancement is claimed, not merely computed

Task-level compare-and-set does not prevent two concurrent completion signals from
each selecting and launching the same next phase. `workflow_runs` therefore carries
`advance_token`, `advance_boot_id`, `advance_claimed_at`:

```sql
-- claim
UPDATE workflow_runs
SET advance_token = ?, advance_boot_id = ?, advance_claimed_at = ?
WHERE id = ? AND status IN ('pending','running') AND advance_token IS NULL
RETURNING id;

-- release
UPDATE workflow_runs
SET advance_token = NULL, advance_boot_id = NULL, advance_claimed_at = NULL
WHERE id = ? AND advance_token = ?;
```

Startup reconciliation clears claims owned by an earlier `process_boot_id`.

### D9 — All terminal paths converge on one finalizer

Today three of five do. `orchestrator.py:380`, `worker_runner.py:333` and
`run_launcher.py:203` call `finalize_run`; **normal subprocess completion does
not** — `worker_runner.py:113-123` calls `complete_run` /
`complete_run_with_incident` directly, and `finalize_run` is reached only from
`_finalize_unreported`, the crash path.

Attaching workflow advancement before converging these would produce a system that
advances when a phase crashes and hangs when it succeeds. Convergence is a
prerequisite for the engine, not a cleanup task.

The finalizer persists terminal state, persists incidents atomically with
failures, records optional-task failures as phase warnings, appends durable
events, publishes live wake-ups, emits lineage, clears cancellation, and signals
advancement **after** commit. Advancement never runs inside the terminal write
transaction.

### D10 — Fingerprints are stamped, and exclude the Git SHA

Fingerprint material: phase key, phase version, the settings identities of the phase's own nodes,
upstream phase-output IDs, schema/algorithm contract version, scenario, and
output-affecting runtime settings.

The raw Git SHA is **excluded**. Including it would invalidate every project on
every deployment. Intentional invalidation is an explicit `phase_version` bump —
which D11 already requires for any output-affecting change, so the two rules are
one rule.

Fingerprints are stamped at planning and publication and never recomputed.
One exception, for a change of how the digest is encoded rather than of what it
names (2026-10: each phase's digest became its own nodes' settings identities):
`api.fingerprint_backfill` re-stamps a current publication only where the formula
it was stamped with, over the snapshot it was built from, still reproduces the
stored digest, and writes the new formula's digest of that same snapshot. A
publication the old formula does not reproduce keeps its digest. A fingerprint is
still never re-derived from a draft, or under a formula that disagrees with what
was stored.
`compute_fingerprints()` (`analysis_state.py:111-146`) survives as the *desired*
fingerprint source; `_run_fingerprint()` (`:453-475`) is deleted.

### D11 — Phase implementations are versioned, not just defined

`workflow_definition_json` pins **structure**. It cannot pin executable Python.
The registry therefore resolves implementations by composite key:

```python
PhaseImplementationKey = tuple[str, int]   # (phase_key, phase_version)
phase_registry.get("data_preparation", version=1)
```

- Never change the behavior of an existing `(phase_key, version)`.
- Any output-affecting change requires a version bump.
- Keep old implementations while non-terminal workflows reference them.
- Startup fails clearly when a non-terminal workflow names an implementation this
  build cannot supply.
- Historical completed workflows stay **readable** when their implementation is
  retired: reading a workflow must never require resolving its implementation.

### D12 — Cross-database publication is an idempotent outbox

SQLite and a project DuckDB cannot share a transaction. Each project gains
`catalog.phase_output_marker`, committed **before** the SQLite publication
transaction:

1. Required tasks reach an accepted terminal state.
2. Run the output validator.
3. Commit the marker in project DuckDB.
4. In one SQLite transaction: insert `phase_outputs`, update
   `project_phase_state`, invalidate descendants, mark the phase published and
   succeeded, append workflow events.
5. Signal advancement.

| Crash boundary | Recovery |
|---|---|
| Before the marker | Resume or reconcile the task frontier |
| During the project transaction | DuckDB rolls back |
| After the marker, before SQLite | Reconciler discovers the marker, finishes publication |
| During the SQLite transaction | SQLite rolls back; reconciler retries |
| After the SQLite commit | Already complete; no-op |
| Failed rerun | Previous current-output pointer retained |

This is the outbox + reconciliation pattern the architecture already commits to at
`02_DATABASE_ARCHITECTURE.md:148`, which states outright that this deployment
model *"does not justify a 2PC infrastructure"*. Only projects with unresolved
workflows or markers are scanned.

### D13 — No circular references in the schema

Two would have arisen and both are removed:

- **`phase_runs.output_id` ↔ `phase_outputs.phase_run_id`.** `phase_runs.output_id`
  is dropped. An executed phase's output is found through the unique
  `phase_outputs.phase_run_id`; a reused phase records `reused_output_id`.
- **`task_runs.current_attempt_id` ↔ `task_attempts.task_run_id`.** Replaced by
  `task_runs.current_attempt_number INTEGER NOT NULL DEFAULT 0`. The current
  attempt is the composite key `(task_run_id, current_attempt_number)` against
  `UNIQUE (task_run_id, attempt_number)`.

The second choice also simplifies the claim protocol — there is no pointer to
back-fill (D14).

### D14 — The task claim and its attempt are one transaction

```sql
-- 1. claim; only the caller receiving a row dispatches
UPDATE task_runs
SET status = 'running', current_attempt_number = current_attempt_number + 1
WHERE id = ? AND status = 'ready'
RETURNING current_attempt_number;

-- 2. insert the attempt with that number and a fresh execution_token
INSERT INTO task_attempts (id, task_run_id, attempt_number, execution_token,
                           process_boot_id, status, started_at)
VALUES (?, ?, ?, ?, ?, 'starting', ?);
```

Both statements commit together. **Dispatch happens only after commit.** A
delayed completion event is accepted only when its `execution_token` matches the
current attempt.

### D15 — Scenarios are normalized to a non-null key

SQLite treats `NULL`s as distinct in unique indexes, so a nullable `scenario_id`
cannot carry uniqueness — multiple baseline rows would silently bypass it. Every
workflow table carries both:

```text
scenario_id   TEXT NULL      -- the real reference; NULL means baseline
scenario_key  TEXT NOT NULL  -- '' for baseline, otherwise the scenario id
CHECK (scenario_key = COALESCE(scenario_id, ''))
```

`scenario_key` is the column used in active-workflow uniqueness, phase-output
generation uniqueness, the `project_phase_state` primary key, idempotency where
scenario participates, and current-output lookups.

### D16 — Event sequences are monotonic, not gapless

> **Amended 2026-10-08.** The durable event log is removed: control-plane
> migration `0008_drop_workflow_events.sql` drops `workflow_events` and the
> `next_event_sequence` allocator. D16 and D17 designed it for an SSE stream to
> replay, and that stream was never served; progress is polled from the
> workflow, phase and task rows instead (`12_ORCHESTRATION.md`, "Progress
> reporting"), so the engine and the publisher appended events that nothing
> read. The event half of D18's retention and of D19's step 4, the "events"
> in D12's second commit, and the audit remark under Consequences describe
> the removed log. A capacity deferral now leaves only its structured
> `phase_deferred` warning in the server log.

Sequences are allocated transactionally from the parent workflow:

```sql
UPDATE workflow_runs SET next_event_sequence = next_event_sequence + 1
WHERE id = ? RETURNING next_event_sequence;
```

Gaps are **legal** — transaction retries and reserved-then-rolled-back numbers
create them, and requiring gaplessness would make the implementation fragile for
no benefit. The invariants are: unique per workflow · monotonically increasing ·
every committed event after a cursor is retrievable · no committed event is
omitted from replay · duplicate delivery is acceptable.

### D17 — SQLite events are the source of truth; the bus carries wake-ups

> **Amended 2026-10-08.** Superseded with D16: the event log is removed (see
> D16's note).

The in-memory bus (`orchestration/events.py:110`) drops events on a 256-deep queue
overflow (`:157-167`). It therefore carries **notifications only**; every payload
is read from SQLite.

**Initial connection** (no `Last-Event-ID`): subscribe → read snapshot and
high-water mark `H` in one read transaction → emit the snapshot labelled
`event_sequence = H` → emit committed events `> H`. **Do not replay the historical
log on initial page load.**

**Reconnection** (`Last-Event-ID = C`): subscribe → read snapshot and `H` → if `C`
is inside retention, replay `C+1 … H` → emit an authoritative snapshot at `H` →
continue with `> H`. If `C` predates retained history: emit
`workflow_reset` / snapshot, set the cursor to `H`, continue.

The current endpoint (`api/routes/runs.py:225-315`) has no `Last-Event-ID`
handling at all — zero hits repo-wide.

### D18 — Retention is defined before anything is deleted

```text
workflow_event_retention_days
workflow_history_retention_days
diagnostics_log_retention_days
```

Never delete active workflow events · never delete a workflow referenced by
current phase state · never delete a phase output referenced by
`project_phase_state` · event compaction must retain an authoritative terminal
snapshot. The initial implementation may retain everything; these semantics exist
so that automatic deletion, when it ships, cannot orphan a current pointer.

### D19 — Project deletion is ordered and idempotent

The restrictive references of D2 mean deletion needs a defined order, owned by the
`ProjectLifecycle` collaborator extracted from `storage/duckdb/backend.py:610-679`
(which today mixes control state and `shutil.rmtree` in one place, in the opposite
order):

1. Refuse while a workflow is active.
2. Delete `project_phase_state`.
3. Delete phase outputs (or allow project cascade once pointers are gone).
4. Delete workflow events, attempts, dependencies, task runs, phase runs,
   workflow runs.
5. Delete configuration snapshots.
6. Delete the project row.
7. Commit SQLite.
8. Delete the project DuckDB and artifacts idempotently.

If step 8 fails, record a filesystem-cleanup incident and retry. **The logical
project is already deleted and must not reappear.**

### D20 — Supported topology is enforced at startup

```text
one API process · one embedded scheduler · one SQLite control database
one DuckDB per project · one active workflow per project and scenario
```

Startup **fails** when more than one API worker is configured, more than one
embedded scheduler is enabled, SQLite migrations are incomplete, the phase
registry is invalid, or a non-terminal workflow references an unavailable phase
implementation. Deployment already runs a single uvicorn worker
(`deploy/systemd/ghsci-watchdog.sh:4`); this makes it an invariant rather than a
convention.

## State transitions

Only the transitions below are legal. Anything else is a bug and must raise.

### Workflow run

| From | To | Trigger |
|---|---|---|
| — | `pending` | Workflow created and committed |
| `pending` | `running` | First phase launched |
| `pending` | `succeeded` | Every selected phase reusable; nothing to execute |
| `pending` | `cancelling` | Cancel requested before dispatch |
| `running` | `succeeded` | No phase remains, or `stop_after_phase` honoured |
| `running` | `failed` | A phase failed, or a prerequisite became unsatisfiable |
| `running` | `cancelling` | Cancel requested |
| `cancelling` | `cancelled` | All in-flight attempts terminal |
| `cancelling` | `succeeded` | Publication completed before cancellation took effect |

Terminal: `succeeded`, `failed`, `cancelled`. No transition leaves a terminal
state. Every transition is a compare-and-set on the prior status.

### Phase run

| From | To | Trigger |
|---|---|---|
| — | `pending` | Created during workflow planning |
| `pending` | `blocked` | An upstream phase is selected and not yet current |
| `pending` / `blocked` | `ready` | All prerequisites current |
| `ready` | `running` | Tasks planned and persisted; phase claimed |
| `ready` | `succeeded` | Valid output reused (`reused_output_id` set) |
| `ready` / `blocked` | `skipped` | Upstream did not succeed, or scope excluded it |
| `ready` | `unavailable` | Registry marks the phase unavailable |
| `running` | `succeeded` | Required tasks succeeded **and** output published |
| `running` | `failed` | A required task permanently failed, or validation failed |
| `running` | `cancelling` | Workflow cancellation |
| `cancelling` | `cancelled` | In-flight attempts terminal |

Terminal: `succeeded`, `failed`, `cancelled`, `skipped`, `unavailable`.

### Publication status

`not_required` → (`pending` → `marker_committed` → `published`), with `failed` as
the terminal error state. A phase reaches `succeeded` only from `published` or
`not_required`.

### Task run

> **Amended 2026-12-22.** A failed task is not retried by itself: the policy, the
> `waiting_retry` state and its sweep were built but nothing ever used them, and a
> re-run reuses finished work. The column and the state stay in the schema, unused.

| From | To | Trigger |
|---|---|---|
| — | `pending` | Created during phase planning |
| `pending` | `blocked` | Has incomplete dependencies |
| `pending` / `blocked` | `ready` | All dependencies succeeded |
| `ready` | `running` | Claimed (D14) |
| `running` | `succeeded` | Attempt succeeded |
| `running` | `ready` | Its process died, attempts remain |
| `running` | `failed` | Failure, or attempts exhausted |
| `blocked` / `pending` / `ready` | `skipped` | A required dependency failed |
| `running` | `cancelling` | Cancellation |
| `cancelling` | `cancelled` | Attempt terminal |
| `running` / `cancelling` | `failed` | Its phase ended `failed` or `unavailable` (2026-12-07) |
| `pending` / `blocked` / `ready` | `skipped` | Its phase ended `failed` or `unavailable` (2026-12-07) |
| any non-terminal | `cancelled` | Its phase ended `cancelled` (2026-12-07) |

Terminal: `succeeded`, `failed`, `skipped`, `cancelled`.

The last three rows are one rule, applied where a phase is completed
(`complete_phase`), in its transaction: a phase that ends short settles the tasks
it had not finished. Several paths end a phase short (a worker that died, a
relaunch that ran out of attempts or raised, a launch that raised, a restart that
found it mid-cancel) and only the first settled tasks, so a task could read
`running` for good under a `failed` phase.

### Task attempt

| From | To | Trigger |
|---|---|---|
| — | `starting` | Inserted with the claim (D14) |
| `starting` | `running` | Worker acknowledged |
| `running` | `succeeded` / `failed` | Reported with a matching `execution_token` |
| `starting` / `running` | `interrupted` | Owned by an earlier `process_boot_id` |
| `running` | `timed_out` | Timeout policy fired |
| `starting` / `running` | `cancelled` | Cancellation, or its phase ended `cancelled` |
| `starting` / `running` | `interrupted` | Its phase ended `failed` or `unavailable` |

Terminal: `succeeded`, `failed`, `interrupted`, `timed_out`, `cancelled`. A
completion event whose `execution_token` is not current is **rejected**, not
applied.

## Runbooks

### Clean-start cutover (P8)

Run by one command rather than manual deletion:

```text
make reset-data RESET_ARGS="--yes"
```

The supported clean-start operation is the same offline physical reset used by
deployments. It validates every configuration-derived target before mutation,
refuses while the API or a worker holds a lifecycle/project lease, removes the
DuckDB and SQLite state plus owned payload roots, and lets a cold start create the
consolidated baseline schemas. Operators who need rollback first snapshot or
archive the configured data volume with their deployment storage tooling.

Two existing facts shape the implementation:

- **The running-process guard already exists.** `LifecycleLock`
  (`storage/lifecycle_lock.py:7-10`) has the API and every worker hold a shared
  `LOCK_SH` for their process lifetime while an offline reset takes a non-blocking
  exclusive `LOCK_EX` (`:82`, `:106`). `scripts/reset_data.py:129` already uses it,
  with a `_probe_db_locks` pre-check at `:57`. Reuse it; do not invent a PID file.
- **There is no `ghsci` console script.** The supported entry point is the
  Make target above, which invokes `scripts/reset_data.py` with the repository's
  environment.

Cache retention: Tier 1 entries are cross-project and keyed by source identity
(OSM extract by `extract_id`+md5, population raster) — they qualify for retention.
Tier 2 entries are per-project under `ctx.artifact_dir`, keyed by
`ctx.input_fingerprint` — they are archived with the project directories.

Cutover sequence: stop the old application → archive the data volume if rollback is
required → run the reset command → deploy the new application → recreate projects →
run data preparation and indicators → verify workflow state, outputs and dashboard
→ keep the old application plus archived data available for rollback.

### Rollback

The cutover discards legacy state, so rollback restores the old application **and**
the archived data together:

1. Stop the new application.
2. Archive the failed new data directory separately.
3. Restore the pre-workflow archived data directory.
4. Restore the matching old application release.
5. Start the old application.
6. Accept that workflows or project data created after cutover are not present.

Acceptable under an explicitly authorised clean start, but it must be drilled
before deployment, not discovered during one.

## Consequences

**Positive.** Chaining survives a closed tab and an API restart. Freshness becomes
a recorded fact rather than a recomputation. Real foreign keys and STRICT tables
replace application-layer integrity for the control plane. Schema evolution stops
requiring table rebuilds. Adding a phase is a registry entry, not a scheduler
change. Three long-deferred slices land: per-task criticality, resume, and the
recovery table specified at `02_DATABASE_ARCHITECTURE.md:143-147`.

**Negative.** There is no intermediate deployable state; P1–P7 accumulate before
anything ships. 23 modules change. The clean start discards history and requires
re-ingesting every project (~15 minutes per city). Two ledgers exist transiently
during development.

**Accepted risk.** A crash inside the narrow window between the project marker and
the SQLite publication leaves a marker the reconciler must find. This is the
outbox pattern's known cost and is preferred to 2PC infrastructure, consistent
with `02_DATABASE_ARCHITECTURE.md:148`.

**Upgrade triggers, recorded so they are not rediscovered.** A second API process
or a worker fleet invalidates D7's single-dispatch-thread reasoning and D20's
topology — at that point move to PostgreSQL with leases and fencing, or adopt DBOS
Transact. An audit requirement beyond the UI's needs is already served by D16/D17.
A phase whose output cannot be safely re-derived after a crash would justify a
stronger publication protocol for that phase alone.

## Note, 2026-12-05: a plan change shipped without a version bump

The data-preparation plan gained a loader (`ndvi_year`, the year's NDVI as a layer of
its own; design `docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`). The
rule above asks for a `phase_version` bump on such a change. It was deliberately not
made, as on every earlier change of the loader chain.

- **Why.** The registry holds one implementation version per phase, and at start-up the
  service checks every unfinished workflow against it (`registry.assert_can_resume`). A
  bump deployed while a run is in flight would keep the service from starting.
- **What happens instead.** A run whose data-preparation phase already has its tasks
  when the deploy happens is refused when that phase is planned again ("replanned task
  DAG differs", in the server log). The worker exits, the phase ends as failed with the
  general "worker exited" message, and the user starts the run again. A run whose phase
  was not yet planned is unaffected.
- **Rule for now.** Deploy a change of plan with no run in flight.

The same holds for the next change of the same design: the two hot-season layers
(`landsat_hot_season`, `s2_hot_season`), added to every plan with no bump.

Making a plan change safe across a deploy (a version per workflow, or a start-up check
that fails the affected run and not the service) is work of its own.

## References

- Plan: `~/.claude/plans/make-a-plan-to-unified-tarjan.md`
- `docs/architecture/02_DATABASE_ARCHITECTURE.md` — cross-DB policy, recovery table
- `docs/architecture/12_ORCHESTRATION.md` — build-vs-buy, run/task model, criticality
- `docs/adr/0001-eliminate-in-memory-storage-adapter.md` — single-implementation posture
