# Orchestration

**Status:** implemented. The orchestrator described here is built and shipped as fresh code in `src/ghsci/orchestration/` (`orchestrator.py`, `dag.py`, `events.py`, `lineage.py`, and the `resolver/` package — `source_canonicalization.py`, `apply_provisioning.py`, `apply_resolution.py`; the indicator planner lives at `src/ghsci/indicators/planner.py`) — the run model, task DAG, SSE event bus, cancellation, resume, and the `/api/v1/runs/*` surface all exist. The legacy `src/ghsci/api/services/` orchestration code (~4,700 LOC) referenced in the "Existing-code alignment" / "Legacy-code disposition" sections below **has been deleted** (no parallel run); those sections are retained as a historical record of the migration, not a pending plan.

This document defines how a GHSCI project apply executes end-to-end: the run model, the task DAG, dispatch semantics, failure handling, cancellation, resume, the API surface, and the v1 reference implementation. It is the layer that ties loaders (`05_DATA_PIPELINE.md`) and indicators (`10_INDICATOR_EXECUTION.md`) into one observable user-visible unit of work.

## Quick reference

**One project apply = one row in `runs` = a DAG of `tasks`.** Current v1 `data_preparation` runs schedule loader-invocation tasks; each task opens one `ingestion_run` carrying the loader's declared transformation steps. `indicator_computation` runs schedule indicator computation tasks, each producing an `indicator_result_set`. Both task kinds can emit OpenLineage events.

**Architectural rules at a glance:**

- **Run state lives in the global orchestration DB** (`runs` and `tasks` tables); canonical task outputs live in the project spatial DB. Tasks reference their `ingestion_run` or `indicator_result_set` record via foreign key.
- **DAG built at apply time** from typed loader/indicator metadata. Cycles defended in depth (sync should already reject).
- **Loader DAG runs to completion before indicator DAG** in v1; v2 may interleave.
- **Bounded concurrency.** asyncio for I/O-bound tasks (default 16 in-flight); `ProcessPoolExecutor` for CPU-bound tasks (default `cpu_count()-1`). Each task declares `worker_profile = "io" | "cpu"`.
- **Idempotency at task dispatch.** Indicator tasks that match an existing `succeeded` result-set can reuse it without invoking the runtime. Loader tasks open or reuse a deterministic `ingestion_run` identity; current v1 still runs the loader body so downstream loaders receive in-memory results, while the idempotency key preserves lineage correctness and stale-reuse protection.
- **Failure propagates downward.** A failed task marks descendants `skipped`; independent branches continue. **Critical task** = one whose output any indicator transitively requires; failed critical task → run goes to `failed`. Otherwise `partial_success`.
- **Cancellation is cooperative.** Workers honor a token at boundaries (between transformation steps, between bulk-write batches).
- **One apply at a time per `(project_id, scenario_id)` in v1.** Re-issuing while one is running returns the in-flight run.
- **Pluggable executor.** The v1 implementation is in-process (asyncio + ProcessPool + DuckDB-backed state). The `Orchestrator` port has ~10 methods; v2 may swap in Celery/Dagster/Prefect behind the same port.
- **Single Python process deployment.** No broker, no scheduler daemon, no separate webserver — the orchestrator runs inside the FastAPI process.

**API surface:** `POST /projects/{id}/data-preparation/run`, `GET /runs/{id}`, `GET /runs/{id}/events` (SSE), `POST /runs/{id}/cancel`, `GET /projects/{id}/runs`, `GET /runs/{id}/tasks/{task_id}`.

The architectural commitment is the **orchestration contract** — what every conformant orchestrator implementation must provide. The v1 reference implementation is custom in-process Python (asyncio + ProcessPoolExecutor + DuckDB), chosen so GHSCI can be deployed without any standalone server, broker, scheduler, or daemon process.

## Why custom in-process (and not Airflow / Dagster / Prefect / Celery)

GHSCI's deployment target is **a single Python process** (laptop or a small server, optionally containerized). The hard constraint is no extra services to install or run.

Heavyweight orchestrators (Airflow, Dagster OSS, Prefect Server, Temporal, Argo) all require a webserver + scheduler + database + (often) broker as separate processes. Task queues (Celery, Dramatiq, RQ) require a Redis or RabbitMQ broker. These are correct choices for distributed data platforms; they are wrong choices for a vertical platform shipped to academic users on laptops.

Library-style alternatives (Hamilton, Prefect 3 LocalExecutor, Luigi, Snakemake) avoid the standalone-server problem but each costs more than a focused 500-line custom executor: Hamilton lacks run-state ownership; Prefect-Local pulls 100 MB of cloud-flavored dependencies and competes with our run model; Luigi has cooled in maintenance; Snakemake/Nextflow are command-line tools awkward to embed in FastAPI.

Industry precedent for "vertical platform owns its executor" is unambiguous: **dbt, Snakemake, Nextflow, Apache Beam DirectRunner, OpenTelemetry Collector** all ship their own DAG executors for the same reason — the executor *is part of the product*, not a generic dependency. GHSCI follows that pattern.

The orchestrator port is small (~10 methods). v2 may swap in Celery, Dagster, or another runtime behind the same port without architectural change — same playbook as the storage abstraction.

## Concepts

```mermaid
flowchart TD
    apply["User clicks Apply"] --> run["runs row<br/>(one project apply)"]
    run --> dag["DAG construction<br/>from config snapshot"]
    dag --> tasks["tasks rows<br/>(loader_step | indicator_compute)"]

    tasks --> sched["Orchestrator<br/>(asyncio scheduler)"]
    sched --> w1["asyncio worker<br/>(I/O-bound)"]
    sched --> w2["ProcessPoolExecutor<br/>(CPU-bound)"]

    w1 --> ir["catalog.ingestion_run"]
    w2 --> ir
    w1 --> rs["curated.indicator_result_set"]
    w2 --> rs

    ir --> task_done["task → succeeded/failed"]
    rs --> task_done
    task_done --> sched

    sched --> sse["SSE stream<br/>(per-run progress)"]
    sched --> ol["OpenLineage events<br/>(run-level always; per-task opt-in)"]
    sched --> agg["Run status<br/>(aggregate)"]
```

| Term | Meaning |
|---|---|
| **Run** | One project apply. One row in `runs`. Has a `config_snapshot_id`, an intent (which loaders/indicators), a status, and a parent of N tasks. |
| **Task** | One unit of work inside a run. In current v1, either one loader invocation or one indicator computation. One row in `tasks`. Carries a foreign key to its produced canonical record (`ingestion_run_id` or `indicator_result_set_id`). |
| **DAG** | The directed graph of tasks for a run, derived at apply time from typed loader/indicator declarations. |
| **Orchestrator** | The component that owns the lifecycle of a run: builds the DAG, dispatches ready tasks, aggregates status, emits events, handles cancellation. Implements the orchestrator port. |
| **Worker** | An execution slot that runs one task at a time. v1 runs the apply (loader chain) in an isolated subprocess and the indicator phase over a bounded in-process thread pool (`executor.indicator_workers`; ready-set scheduling over the producer→composite edges — see `10_INDICATOR_EXECUTION.md` "Failure semantics"). |

## Run model

`runs` table (global orchestration DB):

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | run identifier |
| `project_id` | uuid → `projects.id` | scope |
| `config_snapshot_id` | uuid → `project_config_snapshots.id` | reproducibility anchor |
| `kind` | enum | `data_preparation` (**ingest-only**: the loader chain, no indicator tasks — the ingest half of the single Run analysis command) \| `partial_data_preparation` (reserved: subset re-ingest) \| `indicator_computation` (indicator computation against already-ingested state; launched by `POST …/indicators/run`, referencing the last successful ingest's snapshot — no new snapshot) |
| `intent_json` | json | the resolved selection of loaders + indicators for this run; audit-only, planner uses the snapshot |
| `scenario_id` | uuid \| null | baseline = NULL; **active in v1**. References `catalog.scenario.id`. Flows from this column to every task's canonical output record (`ingestion_run.scenario_id`, `indicator_result_set.scenario_id`) and into all repository reads dispatched by the run. |
| `status` | enum | `pending`, `running`, `succeeded`, `partial_success`, `failed`, `cancelled` |
| `started_at` | timestamp | |
| `completed_at` | timestamp \| null | |
| `error` | text \| null | top-level run error (rare; usually failures are per-task) |
| `created_by` | text | user identifier or `system` |
| `code_version` | text | same `<git-sha>[-dirty]/<package-version>` format used elsewhere |
| `trace_context` | text \| null | W3C `traceparent` from the originating HTTP request; propagates as the parent trace ID for every OpenLineage event the run emits. See [`17_API_DESIGN.md`](17_API_DESIGN.md), "Tracing → OpenLineage". |
| `created_at` | timestamp | |

A **run is an immutable execution record.** Re-applying the same project with the same config snapshot creates a *new* run; the old run's history is preserved for audit and reporting.

## Task model

`tasks` table (global orchestration DB):

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `run_id` | uuid → `runs.id` | parent run |
| `kind` | enum | `loader_step` \| `indicator_compute` \| `materialize` |
| `node_ref` | text | for `loader_step`: `<integration_role>` or `<provider>.<integration_role>` for the loader invocation. For `indicator_compute`: indicator slug. For `materialize`: indicator slug + materialization kind. |
| `depends_on_task_ids` | json (array of uuid) | DAG edges within this run |
| `status` | enum | `pending`, `ready`, `running`, `succeeded`, `failed`, `skipped`, `cancelled` |
| `ingestion_run_id` | uuid \| null | FK to `catalog.ingestion_run.id` for loader_step / materialize tasks |
| `indicator_result_set_id` | uuid \| null | FK to `curated.indicator_result_set.id` for indicator_compute tasks |
| `started_at` | timestamp \| null | |
| `completed_at` | timestamp \| null | |
| `error` | text \| null | task-level error (the canonical output record carries the canonical error detail) |
| `attempt` | int | 1 in v1; reserved for future retry logic |
| `created_at` | timestamp | |

Critical relationship: **the task is the orchestration object; the linked `ingestion_run` or `indicator_result_set` is the canonical-state object.** They live in different DBs (global orchestration vs project spatial), connected by the FK on the task. This separation is intentional: orchestration history (failed attempts, retries, cancellations) lives in the orchestration DB; canonical state (which observations exist, which result_sets are current) lives in the project spatial DB.

## Concrete schemas (API surface)

Pydantic v2 models returned by the API. Naming conventions per `04_CONFIGURATION_MANAGEMENT.md`, "Naming conventions (canonical reference for all schemas)".

### `Run` — what `GET /api/v1/runs/{run_id}` returns

```text
Run

  id                                UUID
  project_id                        UUID
  config_snapshot_id                UUID
  scenario_id                       UUID | None        # baseline = None
  kind                              Literal["data_preparation", "partial_data_preparation",
                                            "indicator_computation", "report_generation"]
  intent                            RunIntent          # see below

  status                            Literal["pending", "running",
                                            "succeeded", "partial_success",
                                            "failed", "cancelled"]
  task_counts                       TaskCounts         # see below

  started_at                        datetime | None
  completed_at                      datetime | None    # null until terminal
  duration_ms                       int | None         # convenience; computed

  created_at                        datetime
  created_by                        str                # free text in v1; auth subject in v2
  code_version                      str                # "<git-sha>[-dirty]/<pkg-version>"
  trace_id                          str                # W3C trace ID

  error                             ProblemDetails | None = None
                                                       # populated only on
                                                       # `failed` runs that
                                                       # failed before any
                                                       # task ran

RunIntent                                              # audit-only; planner uses snapshot
  indicator_slugs                   list[str]          = []
  report_slugs                      list[str]          = []
  loader_node_refs                  list[str]          = []  # resolved upstream loaders

TaskCounts                                             # aggregated for fast UI render
  total                             int
  pending                           int
  ready                             int
  running                           int
  succeeded                         int
  failed                            int
  skipped                           int
  cancelled                         int
```

### `Task` — what `GET /api/v1/runs/{run_id}/tasks/{task_id}` returns

```text
Task

  id                                UUID
  run_id                            UUID
  kind                              Literal["loader_step",
                                            "indicator_compute",
                                            "materialize"]
  node_ref                          str
                                                       # loader_step: "<integration_role>"
                                                       # indicator_compute: "<indicator_slug>"
                                                       # materialize: "<indicator_slug>:<kind>"
  depends_on_task_ids               list[UUID]         = []
                                                       # DAG edges within this run
  is_critical                       bool               = False
                                                       # if true, failure → run "failed";
                                                       # else → run "partial_success"
  worker_profile                    Literal["io", "cpu"]
                                                       # which pool the task ran on

  status                            Literal["pending", "ready", "running",
                                            "succeeded", "failed",
                                            "skipped", "cancelled"]

  ingestion_run_id                  UUID | None        # FK to catalog.ingestion_run
                                                       # for loader_step / materialize
  indicator_result_set_id           UUID | None        # FK to indicator_result_set
                                                       # for indicator_compute

  started_at                        datetime | None
  completed_at                      datetime | None
  duration_ms                       int | None
  attempt                           int                = 1   # reserved; v1 always 1
  created_at                        datetime

  error                             ProblemDetails | None = None
                                                       # canonical detail still
                                                       # lives on the canonical
                                                       # record's error field

  reuse                             ReuseInfo | None   = None
                                                       # populated when the
                                                       # duplicate-run guard
                                                       # short-circuited execution

ReuseInfo
  reused_from_id                    UUID               # the prior succeeded
                                                       # ingestion_run_id /
                                                       # indicator_result_set_id
  reused_at                         datetime
```

### `Page[T]` — pagination envelope (per `17_API_DESIGN.md`)

```text
Page[T]

  items                             list[T]
  next_page_token                   str | None         # opaque cursor; null = end
  total_estimate                    int | None         # optional; backends that
                                                       # can't compute cheaply omit
```

### `OrchestrationEvent` — SSE event payloads

The SSE stream at `GET /api/v1/runs/{run_id}/events` emits these typed events. Each event has a stable `event` name (used as `event:` line in the SSE stream) and a JSON `data` payload.

```text
OrchestrationEvent  (tagged union; discriminator = "event")

  RunStatusEvent
    event                           Literal["run_status"]
    run_id                          UUID
    status                          RunStatus
    task_counts                     TaskCounts
    emitted_at                      datetime

  TaskStatusEvent
    event                           Literal["task_status"]
    run_id                          UUID
    task_id                         UUID
    kind                            TaskKind
    node_ref                        str
    status                          TaskStatus
    started_at                      datetime | None
    completed_at                    datetime | None
    ingestion_run_id                UUID | None
    indicator_result_set_id         UUID | None
    emitted_at                      datetime

  ExpectationSummaryEvent           # emitted at loader-step completion
                                    # when an ExpectationSet ran
    event                           Literal["expectation_summary"]
    run_id                          UUID
    task_id                         UUID
    summary                         ExpectationSummary  # see 05_DATA_PIPELINE.md
    emitted_at                      datetime

  HeartbeatEvent                    # comment line per 17_API_DESIGN.md;
                                    # no JSON payload — the SSE comment
                                    # frame is `: heartbeat\n\n`
```

`ProblemDetails` is the RFC 9457 shape from `17_API_DESIGN.md`; reused so the SDK has one error type across the whole API.

### Request body for `POST /api/v1/projects/{id}/data-preparation/run`

The apply handler takes **the full `ProjectConfig`** as its request body (parsed
and completeness-validated at apply, then frozen as an immutable snapshot — see
`04_CONFIGURATION_MANAGEMENT.md`, "Draft vs snapshot"). There is no `ApplyRequest`
wrapper and **no `indicator_selection`** field: apply is **ingest-only** (the
loader chain, zero indicator tasks). Indicator selection happens in the separate
`POST …/indicators/run` path, where `resolve_indicator_run_args` probes prior
project state (features / observations / result-sets) to pick schedulable slugs.

The only query parameter is `refresh: bool` (default `false`) — the cache-bust
that re-downloads / re-computes every cached artifact and opens fresh ingestion
runs. It is operational, never part of the config snapshot or the apply identity.

The Idempotency-Key header is honored for retries (per `17_API_DESIGN.md`); its
body fingerprint is the `ProjectConfig` hash, not a separate body field.

### Closed enums

```text
RunKind        = Literal["data_preparation", "partial_data_preparation",
                         "indicator_computation", "report_generation"]

RunStatus      = Literal["pending", "running", "succeeded",
                         "partial_success", "failed", "cancelled"]

TaskKind       = Literal["loader_step", "indicator_compute", "materialize"]

TaskStatus     = Literal["pending", "ready", "running",
                         "succeeded", "failed",
                         "skipped", "cancelled"]

WorkerProfile  = Literal["io", "cpu"]
```

These enums are closed and defined in code. (The catalog API's `GET /api/v1/catalog/enums` exposes a curated set — `relationship_kinds`, `value_types`, `quality_flags`, `update_frequencies`, `languages`, `countries`, `crs` — for frontends/SDKs; the run-kind / task-kind / status enums are not currently surfaced through that endpoint.)

## DAG construction (at run time)

Since the **ingest/indicator split** (see "Quick reference" and the `runs.kind`
table), the two run kinds build two different DAGs:

- **`data_preparation` runs are loader-only** — the resolved loader chain, **zero indicator
  tasks** (the ingest half of the single Run analysis command).
- **`indicator_computation` runs are indicator-only** — they reference the last
  successful ingest's snapshot (no new ingest) and schedule indicators whose
  inputs are satisfied by prior project state, resolved by
  `resolve_indicator_run_args` (`src/ghsci/indicators/planner.py`) probing the
  features / observations / result-sets a prior ingest wrote.

```mermaid
flowchart TD
    snap["config_snapshot"] --> kind{"run.kind"}
    kind -->|data_preparation| lchain["Resolve loader chain<br/>(ProjectConfig → loaders + sources)"]
    lchain --> steps["Expand loaders to loader tasks<br/>(current v1: one task per loader invocation,<br/>NO indicator tasks)"]
    kind -->|indicator_computation| probe["resolve_indicator_run_args<br/>(probe prior features / observations / result-sets)"]
    probe --> rev1["Reverse-walk indicator dependencies<br/>(IndicatorResultInput chain)"]
    rev1 --> ind_tasks["One task per schedulable indicator"]
    steps --> edges["Compute edges from input/output<br/>relationships"]
    ind_tasks --> edges
    edges --> cycle{"Cycle?"}
    cycle -->|yes| fail["Fail run<br/>(should be impossible — sync rejects)"]
    cycle -->|no| topo["Topological order<br/>+ persist tasks rows"]
    topo --> ready["Mark leaf tasks 'ready'"]
```

Algorithm, **`data_preparation` (loader-only)**:

1. Resolve the loader chain for the snapshot (`ProjectConfig` → loaders + sources + params per integration_role).
2. Expand each included loader into one task per loader invocation. The task runs that loader's declared `transformation_steps` in order.
3. Compute edges: a loader task depends on the task for each of its `upstream_loaders`.
4. Detect cycles defensively (sync should already reject; this is defense in depth).
5. Persist all `tasks` rows under the new `run_id`. Mark tasks with no incomplete predecessors as `ready`.

Algorithm, **`indicator_computation` (indicator-only)**:

1. `resolve_indicator_run_args` selects schedulable slugs by probing the **actual** features / observations / result-sets a prior ingest wrote — not a stored selection.
2. Resolve the *transitive closure* of indicator dependencies: for each indicator, include all `IndicatorResultInput` upstream indicators recursively. (The loader inputs are already satisfied by the referenced ingest; this run adds no loader tasks.)
3. Add one task per schedulable indicator.
4. Add tasks for any declared materializations configured to run eagerly (v1: none; lazy-on-request only).
5. Compute edges: an indicator depends on the indicators referenced by its `IndicatorResultInput`s.
6. Detect cycles defensively, then persist all `tasks` rows under the new `run_id` and mark leaf tasks `ready`.

DAG construction is **read-only against the project spatial DB**: it inspects synced indicator metadata, the loader registry, and (for `indicator_computation`) prior canonical state, but writes no canonical rows. All writes are to the orchestration DB.

## Execution semantics

### Dispatch loop

```text
while run.status == "running":
    if cancellation_requested:
        cancel_in_flight_tasks()
        skip_pending_tasks()
        run.status = "cancelled"
        break

    ready_tasks = select_tasks(run_id, status="ready")
    while ready_tasks and worker_slots_available():
        task = ready_tasks.pop()
        worker = pick_worker_pool(task)        # asyncio or process pool
        worker.dispatch(task)                  # marks task running, starts work
    await any_task_completion()                # event-driven, not polling
    on_task_complete(task):
        update_descendants_readiness()
        update_run_status()
```

### Worker pool selection

| Task profile | Worker pool | Reason |
|---|---|---|
| HTTP fetch, DB read/write, file I/O | `asyncio` task | I/O-bound; one process, many concurrent in-flight; cheap |
| OSM PBF processing, rasterio reads, network analysis (rustworkx), zonal stats, large geopandas operations | `ProcessPoolExecutor` | CPU-bound; bypasses the GIL; work is parallelizable across cores |

Each loader task / indicator declares its profile with a `worker_profile: "io" | "cpu"` attribute on its decorator. The orchestrator dispatches accordingly. Mixed-profile tasks run on the CPU pool by default.

Bounded concurrency:

- `io_concurrency` (default: 16) — max in-flight asyncio tasks.
- `cpu_workers` (default: `os.cpu_count() - 1`) — process pool size.

Both are configurable per-deployment; defaults are conservative for laptop deployment.

### Idempotency at task dispatch (resume support)

Before invoking the loader/indicator runtime, the worker checks the duplicate-run guard for that task's identity:

- **`loader_step` tasks** key on `(idempotency_key)` against `catalog.ingestion_run` (where the key is composed per `06_CANONICAL_DATA_MODEL.md`, "Ingestion idempotency"). Current v1 treats this as a loader-run identity/reuse guard, but still invokes the loader body so downstream loaders receive `LoaderRunResult` objects in memory.
- **`indicator_compute` tasks** key on `(indicator_slug, input_fingerprint, scenario_id, network_mode)` against `curated.indicator_result_set`. `network_mode` (the apply's `street_network.profile`) is a parallel run dimension beside `scenario_id` — stamped on `indicator_result_set` (not on `runs`), and folded into `input_fingerprint`, so walk/bike/car applies never collide. See `06_CANONICAL_DATA_MODEL.md`.

If a `succeeded` indicator result-set already exists with matching identity, the worker:

1. Records the existing result-set id on the task (`indicator_result_set_id`).
2. Marks the task `succeeded` without invoking the runtime.
3. Emits a "reused" event (OpenLineage `RUNNING_AS_PLANNED` with a `reused: true` facet).

For loader tasks, current v1 records/reuses the matching `ingestion_run_id` but executes the loader body under that identity. Canonical writes are idempotent on the repository identity keys and retire/insert semantics. A future read-back path can make unchanged loader tasks a true no-op without changing the public model.

This makes indicator re-runs a no-op when nothing has changed, and gives loader re-runs stable lineage while avoiding stale-output reuse. Resume after partial failure reuses successful canonical records where the runtime supports read-back/no-op behavior and re-runs unfinished work otherwise.

This is the core payoff of the idempotency work done in earlier iterations.

### Failure propagation

When a task transitions to `failed`:

1. The task's canonical output record is `failed` (already set by the loader/indicator runtime).
2. All descendants in the DAG transition to `skipped` with an `error` referencing the failing task id.
3. Other independent branches continue to run.

When a task transitions to `cancelled` (via run-level cancellation):

1. In-flight tasks receive a cooperative cancellation signal (workers check the cancellation token at boundaries: between major loader phases, between bulk-write batches in an indicator, before each `nearest_pois`-style operation).
2. Pending tasks that have not yet started are marked `cancelled`.
3. A task's canonical output record transitions to its own `cancelled` state.

### Run status aggregation

Computed from task statuses on every task transition:

| Run status | Condition |
|---|---|
| `pending` | Run created but no task has started. |
| `running` | At least one task `running` or `ready`; no fatal failure. |
| `succeeded` | All tasks `succeeded`. |
| `partial_success` | All tasks terminal; some `succeeded` and some `failed`/`skipped`; **no critical task failed.** |
| `failed` | A **critical** task failed. (See below.) |
| `cancelled` | User-cancelled. |

A task is **critical** if it produces an output that any indicator in the run's selection (transitively) requires. The DAG-construction step records criticality on each task at apply time; the aggregation rule just reads that flag.

This produces the right user experience: if one optional composite indicator fails (e.g. its weights config was malformed), the run is `partial_success` and other indicators' results are still usable. If the population loader fails, the run is `failed` because nothing downstream can succeed.

## API surface

All endpoints under `/api/v1`. Pydantic-modelled request/response shapes; OpenAPI auto-generated; SDKs derived for the SvelteKit frontend and Python notebooks.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/projects/{id}/data-preparation/run` | Trigger a project apply (ingest-only). Body: the full `ProjectConfig`. Query: `refresh: bool` (cache-bust). `scenario_id` is currently hardcoded `None` (scenarios parked — slice 2c). Returns `{run_id}`. Idempotent against an in-flight `running` run for the same `(project_id, scenario_id)` — returns the existing run rather than starting a new one. |
| `GET` | `/runs/{run_id}` | Run state + task list. Pageable task list with status counts. |
| `GET` | `/runs/{run_id}/events` | SSE stream of `task_started`, `task_completed`, `task_failed`, `task_skipped`, `run_completed` events. Used by the SvelteKit run-detail page. |
| `POST` | `/runs/{run_id}/cancel` | Returns 202; cancellation is asynchronous (cooperative). |
| `GET` | `/projects/{id}/runs?limit=…&since=…` | Paginated run history. |
| `GET` | `/runs/{run_id}/tasks/{task_id}` | Detail for one task, including the linked `ingestion_run_id` / `indicator_result_set_id` and any quarantine summary. |

The `data_preparation` endpoint is **idempotent at the project level** in v1: only one `running` or `pending` run per `(project_id, scenario_id)` may exist at a time. A second `POST /data-preparation/run` while one is in flight returns the existing run. v2 may relax this to allow concurrent applies for different scenarios.

## SSE event stream

Each run exposes an SSE stream at `/runs/{run_id}/events`. Frontend clients (and any external listener) subscribe to receive:

```text
event: task_status
data: {"task_id": "...", "status": "running", "kind": "loader_step", "node_ref": "network.derive", "started_at": "..."}

event: task_status
data: {"task_id": "...", "status": "succeeded", "completed_at": "...", "ingestion_run_id": "..."}

event: run_status
data: {"run_id": "...", "status": "running", "tasks_total": 17, "tasks_succeeded": 8, "tasks_running": 2, "tasks_pending": 7, "tasks_failed": 0}

event: run_status
data: {"run_id": "...", "status": "partial_success", "completed_at": "..."}
```

Stream contract:

- Heartbeats every 15 s when no other event has been emitted (keeps intermediaries from closing idle connections).
- Late subscribers receive an immediate `run_status` snapshot, then live events.
- Stream closes when the run reaches a terminal state.

The backend already uses `fastapi-sse`; this stream replaces the ad-hoc per-job SSE in `job_stream.py` with a per-run stream.

## OpenLineage at the run level

V1 emits **run-level** OpenLineage events by default; per-task events are an opt-in (off by default for the single-machine deployment, where there is no consumer for the higher-volume per-task stream).

| Event | Trigger | OpenLineage `eventType` |
|---|---|---|
| Run START | Run transitions `pending → running`. | `START` |
| Run COMPLETE | Run reaches `succeeded` or `partial_success`. | `COMPLETE` |
| Run FAIL | Run reaches `failed`. | `FAIL` |
| Run ABORT | Run reaches `cancelled`. | `ABORT` |

Each event:

- `run.runId` = `runs.id`.
- `job.namespace` = project id; `job.name` = `apply.<run.kind>`.
- Custom facets: `ghsci.configSnapshotId`, `ghsci.codeVersion`, `ghsci.scenarioId`, `ghsci.taskCounts` (succeeded / failed / skipped / cancelled).

### Per-task emission (opt-in)

Per-task OpenLineage events (one per `ingestion_run` and one per `indicator_result_set`) are emitted only when `DeploymentConfig.lineage.emit_per_task = true`. Default is `false` for v1's single-machine deployment, where the higher event volume has no consumer (no lineage UI, no audit dashboard ships in v1). When enabled, per-task events carry a `parentRun` facet pointing at the run-level event — the canonical OpenLineage parent/child mechanism — and the ingestion / indicator contracts in [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) and [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) apply.

Operators running GHSCI behind an OpenLineage HTTP collector (Marquez, OpenLineage Proxy, etc.) flip the flag and get full per-task lineage; the single-laptop default keeps emission cheap.

## v1 reference implementation

The architectural commitment is the contract above. The v1 implementation is custom in-process Python:

- **Concurrency**: `asyncio` event loop in the FastAPI process for I/O tasks; `concurrent.futures.ProcessPoolExecutor` for CPU tasks.
- **State**: DuckDB orchestration DB (`runs`, `tasks` tables — see `02_DATABASE_ARCHITECTURE.md` and `06_CANONICAL_DATA_MODEL.md`). Schema is delivered as fresh migrations under a v1 migrations directory. The legacy `migrations/0001_init.sql` through `0013_runs_tasks_artifacts.sql` are **deleted in `20_MIGRATION_STRATEGY.md` Phase 7** in the same PR that ships the new orchestrator (no parallel run, no backward-compatibility window).
- **Module layout** (as built):

  ```text
  src/ghsci/orchestration/
    __init__.py
    orchestrator.py     # the Orchestrator: run lifecycle, DAG execution,
                        # dispatch, cancellation/resume, run/task state
    dag.py              # DAG construction from typed loader/indicator metadata
    resolver/           # ProjectConfig → loader chain + sources + params
                        #   source_canonicalization.py, apply_provisioning.py,
                        #   apply_resolution.py, __init__.py
    events.py           # SSE event bus (OrchestrationEventBus)
    lineage.py          # OpenLineage emission

  src/ghsci/indicators/
    planner.py          # schedulable-indicator resolution (probes prior
                        # project state for indicator_computation runs)
  ```

- **Lines of code (target)**: ~600–900 LOC for the orchestrator core, not counting the DAG-construction logic which is bounded by indicator/ loader catalog size and is covered by the existing typed metadata.
- **No new external dependencies.** asyncio and ProcessPoolExecutor are stdlib; DuckDB is already a project dependency; OpenLineage events are emitted via the existing transport (file / HTTP).

### Orchestrator port (the swappable interface)

The architectural commitment is the `Orchestrator` protocol below. Any v2 backend (Celery, Dagster, Prefect, distributed custom) implements this same protocol; the FastAPI layer depends only on it.

```text
class Orchestrator(Protocol):
    # ----- Run lifecycle -----
    def start_run(
        self,
        *,
        project_id: ProjectId,
        snapshot_id: ConfigSnapshotId,
        kind: Literal["data_preparation", "partial_data_preparation", "indicator_computation", "report_generation"],
        scenario_id: ScenarioId | None = None,
        created_by: str,
    ) -> RunId: ...
    """Build the DAG, persist tasks rows, mark leaves ready, return run_id.
    Idempotent against an in-flight run for the same
    (project_id, scenario_id) — returns the existing run.
    Raises:
      - ValidationError on cycle detection
      - DuplicateRunError if guard violated
    """

    def get_run(self, run_id: RunId) -> Run: ...
    """Return run with aggregated status + task counts."""

    def list_runs(
        self,
        project_id: ProjectId,
        *,
        limit: int = 50,
        since: datetime | None = None,
    ) -> Page[Run]: ...

    def cancel_run(self, run_id: RunId) -> None: ...
    """Set cancellation flag; cooperative — workers honor at boundaries.
    Returns immediately (202 from the API). Run reaches `cancelled`
    asynchronously."""

    # ----- Task introspection -----
    def get_tasks(
        self,
        run_id: RunId,
        *,
        status_filter: list[TaskStatus] | None = None,
        page_token: PageToken | None = None,
    ) -> Page[Task]: ...

    def get_task(self, task_id: TaskId) -> Task: ...

    # ----- Event subscription -----
    def subscribe_events(
        self, run_id: RunId
    ) -> AsyncIterator[OrchestrationEvent]: ...
    """SSE-shaped event stream for one run. Late subscribers get an
    immediate run_status snapshot then live events. Closes on terminal
    state."""

    # ----- Background-loop entry points (called by FastAPI lifespan) -----
    async def run_loop(self) -> None: ...
    """The dispatch loop. Selects ready tasks, dispatches to worker
    pools, handles task completion, updates aggregated run status,
    emits events. Runs forever until shutdown is awaited."""

    async def shutdown(self, timeout_s: float = 30.0) -> None: ...
    """Gracefully stop accepting new dispatches; await in-flight tasks
    up to timeout_s; mark unfinished tasks `cancelled` if exceeded."""
```

The `Run`, `Task`, `OrchestrationEvent`, `Page[T]`, and identifier types are Pydantic v2 models defined in `orchestration/interface.py`. Their schemas are auto-generated for the public API and the frontend SDK (per the Pydantic-IDL rule from `08_INDICATOR_AUTHORING.md`).

This protocol is **stable**: changes are additive (new optional fields on existing models, new enum values) or behind a versioned API path. Breaking changes go through the same SemVer-deferred posture as indicator versions (`09_INDICATOR_LIFECYCLE.md`).

A v2 distributed implementation (Celery, Dagster, Prefect) replaces `in_process.py` behind this same `Orchestrator` protocol. The rest of the codebase depends only on the protocol.

## Legacy-code disposition (build fresh, delete in same milestone)

GHSCI ships ~4,700 lines of orchestration code today across `src/ghsci/api/services/`. The architecture above is delivered as **fresh code in a new `src/ghsci/orchestration/` module**, not as a refactor of the legacy. The legacy is **deleted in `20_MIGRATION_STRATEGY.md` Phase 7**, in the same PR (or tight PR pair) that ships the new orchestrator and migrates the SvelteKit frontend's SDK to `/api/v1/runs/*`. There is no parallel run, no backward-compatibility window, no extended deprecation period.

The legacy file mapping below is **reference for understanding** — which patterns worked, which row shapes proved useful, what edge cases need handling — not a refactor map. Once the new code is green against the apply-smoke test, the legacy goes.

### Reference value of legacy files

| Legacy file | What it teaches |
|---|---|
| `run_store.py` (589 LOC) | Run/task persistence patterns; DuckDB transaction shapes that worked. |
| `task_scheduler.py` (242 LOC) | asyncio dispatch + cancellation patterns. |
| `job_stream.py` (63 LOC) | SSE patterns that worked in practice with `fastapi-sse`. |
| `indicator_run_planner.py` (74 LOC) | How indicator dependency resolution was approximated. |
| `job_runner.py` + `job_executor.py` + `step_manager.py` | Failure / retry edge cases observed in production. |
| `jobs_store.py` (620 LOC) | The old "jobs" semantics that the new `runs` + `tasks` model supersedes (concept reduction: jobs and runs were two names for the same thing). |
| `job_logs.py`, `job_paths_resolver.py`, `job_status.py` | Error/path/status helpers — concepts subsumed by the canonical output records (`ingestion_run`, `indicator_result_set`) in the new model. |

### What disappears in the cutover

The "job" terminology disappears from the public API entirely. Every "job" today is one of:

- A *run* (project-level apply, tracked in `runs`).
- A *task* (one DAG node, tracked in `tasks`).
- A canonical output record (`ingestion_run` or `indicator_result_set`).

External `/api/v1/jobs/*` endpoints stay live during build-out and are removed alongside the legacy code in Phase 11.

### Net code change at cutover

| | Before (during parallel build-out) | After (post-Phase 11) |
|---|---|---|
| Orchestration code | ~4,700 LOC legacy + ~1,500–2,000 LOC fresh = ~6,200 LOC parallel | ~1,500–2,000 LOC across 7 files in `src/ghsci/orchestration/` |
| Concept count | jobs, runs, tasks, steps, logs, paths, executors, schedulers + new run/task model | runs, tasks, orchestrator port (clean) |
| Public API surface | `/api/v1/jobs/*` + `/api/v1/runs/*` (parallel) | `/api/v1/runs/*` only |
| Migrations | legacy `0001`–`0013` + fresh `v1/0001`+ in parallel | fresh `v1/0001`+ only |
| External dependencies | none added | none added |

The architectural goal is **concept reduction** (collapse jobs + runs
+ steps into the run/task/canonical-output trio) and **module reduction**
(7 files in one module replace 19 files spread across services). The deletion happens in one phase precisely because the new code has been running in parallel — the cutover is a coordinated PR per logical group, not a long incremental refactor.

### Migration sequence (parallel build-out, en-bloc cutover)

1. **Build a fresh `orchestration/` module from scratch** with `interface.py`, `state.py`, `dispatch.py`, `events.py`, `workers.py`, `dag.py`, `in_process.py`. The legacy `run_store.py`, `task_scheduler.py`, `job_stream.py`, `indicator_run_planner.py` are reference for understanding — read for patterns, then deleted in step 6.
2. **`dag.py` handles the full DAG** — both loader and indicator subgraphs — built from the typed metadata of the new `@source_loader` and `@indicator` decorators.
3. **Land the canonical schema in fresh migrations starting from `0001`** (under a new v1 migrations directory).
4. **Cut new `/api/v1/runs/*` endpoints** from `orchestration/`.
5. **Migrate the SvelteKit frontend's SDK** to call `/api/v1/runs/*` (regenerate from new openapi.json; update existing job-status / job-list components to use run terminology).
6. **Delete the legacy code in the same milestone** — `jobs_store.py`, `jobs_service.py`, all `job_*.py`, plus `routes/jobs.py`. (~4,700 LOC removed.) Legacy migrations `0001`–`0013`, legacy storage backend, legacy datasource loaders, and the legacy `@indicator` decorator + builtins are deleted in *their own owning milestones* (Phases 5, 8, 10 respectively in `20_MIGRATION_STRATEGY.md`) when their replacements land — same pattern: build fresh, swap in, delete legacy in the same PR.

This sequence is part of `20_MIGRATION_STRATEGY.md` Phase 7. Phase 11 is a final-verification pass only — not a deletion phase, because all deletions have already happened in their owning milestones.

## v1 / v2 line

| Item | v1 posture | v2 |
|---|---|---|
| Distributed execution | In-process only. | Swap `in_process.py` for `celery.py` / `dagster.py` / equivalent behind the `Orchestrator` port. |
| Concurrent applies per project | One at a time per `(project_id, scenario_id)`. | Allow concurrent applies for distinct scenarios. |
| Loader DAG and indicator DAG interleaving | Loader DAG runs to completion before any indicator task starts. | Allow streaming: an indicator task can start as soon as its specific upstream tasks complete, even if other unrelated loaders are still running. |
| Cron / scheduled applies | Not supported (applies are user-triggered). | Add a scheduler service or rely on a swap to Prefect/Dagster. |
| Retry policies | None — failed runs/tasks are re-requestable manually. | Per-task retry-with-backoff configurable on the loader/indicator decorator. |
| Run history retention | Indefinite. | Add retention policy. |
| Cross-project run dashboard | None — frontend is per-project. | Aggregate run dashboard if multi-project deployments emerge. |
| OpenTelemetry traces (in addition to OpenLineage events) | Not emitted in v1. OpenLineage covers lineage + per-task observability for our single-process deployment. | When v2 introduces distributed execution, OTel traces become valuable for cross-process call tracing. The two systems are complementary (OpenLineage = data lineage; OpenTelemetry = code execution); both can be emitted from the same orchestrator. |

These are explicitly deferred. The v1 reference implementation is correct and observable for single-machine use; scale-out is a re-implementation of the orchestrator port, not an architectural change.

## Verification

The orchestration contract is validated when:

1. **Apply round-trip.** A user clicks Apply on a fresh project; the run advances through `pending → running → succeeded`; every indicator's `result_set` has `status='succeeded'`; SSE events correlate to task transitions; OpenLineage events emit at run + task level.
2. **Resume.** Killing the process mid-apply leaves the run with some `succeeded` tasks and some `running` tasks. Re-issuing the apply transitions `running` tasks to `failed` (orphan detection on restart) and creates a new run that reuses canonical records where available, re-running loader bodies as needed to reconstruct in-memory downstream inputs.
3. **Partial success.** Forcing one non-critical indicator to fail results in `partial_success` with other indicators' results present and queryable.
4. **Cancellation.** `POST /runs/{id}/cancel` during a long-running task transitions in-flight tasks to `cancelled` within one cooperative-checkpoint window (≤ several seconds for typical work).
5. **Idempotent re-apply.** Re-issuing an `data_preparation` for an unchanged snapshot creates a new run whose loader tasks reuse the same logical `ingestion_run` identities while re-executing the loader bodies in current v1; indicator tasks can skip execution when their result-set fingerprint already exists.
6. **No standalone process.** `pip install -e .` and `uvicorn ghsci.api:create_app_from_deployment --factory` is sufficient to run the entire orchestrator. No Redis, no broker, no scheduler daemon.

## Cross-references

- `02_DATABASE_ARCHITECTURE.md` — `runs`/`tasks` table schemas in the global orchestration DB.
- `06_CANONICAL_DATA_MODEL.md` — canonical output records (`ingestion_run`, `indicator_result_set`) the orchestrator wires to via FK.
- `05_DATA_PIPELINE.md` — loader DAG semantics; current v1 loader invocations become orchestration tasks.
- `10_INDICATOR_EXECUTION.md` — indicator planner/worker mechanics; the planner is invoked for indicator orchestration tasks.
- `04_CONFIGURATION_MANAGEMENT.md` — save vs apply; apply creates a run.
- `14_SCENARIO_ARCHITECTURE.md` — `scenario_id` reservation on `runs`.
- `20_MIGRATION_STRATEGY.md` Phase 7 — the orchestration refactor sequence.
