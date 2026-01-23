# API Architecture

## Overview

The API layer handles request processing, job orchestration, and real-time updates. It sits between clients and the backend execution engine.

```
┌─────────────────────────────────────────────────────────────────────┐
│                         Client Request                               │
└─────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Request Processing                                │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐          │
│  │ Validation   │───▶│ Orchestrator │───▶│ Response     │          │
│  │ (Pydantic)   │    │ (DAG)        │    │ (202/JSON)   │          │
│  └──────────────┘    └──────────────┘    └──────────────┘          │
└─────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Job Execution                                     │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐          │
│  │ Scheduler    │───▶│ Worker Pool  │───▶│ SSE Stream   │          │
│  │ (Queue)      │    │ (Executor)   │    │ (Updates)    │          │
│  └──────────────┘    └──────────────┘    └──────────────┘          │
│                              │                                       │
│                    ┌─────────▼──────────┐                           │
│                    │  StepManager      │                           │
│                    │  (progress/SSE)   │                           │
│                    └───────────────────┘                           │
└─────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Persistence                                       │
│  ┌──────────────┐    ┌──────────────┐                               │
│  │ DuckDB       │    │ File System  │                               │
│  │ (jobs/tasks) │    │ (outputs)    │                               │
│  └──────────────┘    └──────────────┘                               │
└─────────────────────────────────────────────────────────────────────┘
```

## Module Structure

```
src/ghsci/api/
├── server.py              # App initialization, lifespan
├── models.py              # Pydantic request/response models
├── exceptions.py          # API exceptions
├── dependencies.py        # Dependency injection
│
├── routes/                # Request handlers
│   ├── indicators.py      # Indicator operations
│   ├── jobs.py            # Job operations
│   ├── projects.py        # Project operations
│   ├── results.py         # Result access
│   ├── sse.py             # Server-Sent Events
│   └── status.py          # Health checks
│
├── services/              # Business logic
│   ├── job_executor.py    # Indicator execution
│   ├── job_runner.py      # Worker pool
│   ├── task_scheduler.py  # DAG scheduling
│   ├── step_manager.py    # Step-based progress tracking
│   ├── job_status.py      # Job status updates
│   ├── job_stream.py      # SSE management
│   └── run_store.py       # Persistence
│
└── utils/                 # Utilities
    └── serialization.py   # JSON/hash utilities
```

## Request Flow

### Job Submission

```
1. Request Received
   ├── Pydantic validates request body
   ├── Parameter validator checks indicator-specific rules
   └── Return 400 if invalid

2. Orchestration
   ├── Snapshot current config (isolation)
   ├── Resolve prerequisites (topological sort)
   ├── Create run record in DuckDB
   ├── Create task records with dependencies
   ├── Create job records for each task
   └── Return 202 Accepted + job_id(s)

3. Scheduling (async, every 1s)
   ├── Query tasks WHERE status='queued'
   ├── Check dependencies satisfied
   └── Enqueue ready tasks to worker pool

4. Execution (background worker)
   ├── Initialize StepManager (define execution steps)
   ├── Check artifact cache
   │   ├── HIT: Materialize outputs → done
   │   └── MISS: Continue...
   ├── Load prerequisite artifacts
   ├── Load input layers (with progress updates)
   ├── Build execution context (region, CRS)
   ├── Execute indicator function
   ├── Save outputs
   ├── Register artifact
   └── StepManager updates status/progress at each phase

5. Updates (SSE)
   └── StepManager publishes status/progress/step events
```

### Result Retrieval

```
1. Request: GET /results/{job_id}
2. Load job record from database
3. Check job status is 'completed'
4. Load output artifacts
5. Return file or metadata
```

## Core Concepts

### Job

A single indicator execution request.

```python
Job:
  id: UUID
  indicator_id: str
  status: queued | running | completed | failed | cancelled
  step: str | None  # Current execution phase
  outputs: list[OutputArtifact]
  progress: float | None  # 0.0-1.0
  error: str | None
  message: str | None  # Human-readable status message
```

### Run

A group of related tasks (DAG execution).

```python
Run:
  run_id: UUID
  tasks: list[Task]
  context: dict  # Config snapshot
  status: str
```

### Task

A single node in the execution DAG.

```python
Task:
  task_id: UUID
  run_id: UUID
  indicator_id: str
  cache_key: str
  depends_on: list[UUID]
  job_id: UUID  # Links to Job record
  status: str
```

### OutputArtifact

A single output file from indicator execution.

```python
OutputArtifact:
  kind: vector | raster | network | table
  format: str  # parquet, tif, gpkg
  path: str
  mime: str | None
```

## Key Design Patterns

### Async/Await
- All route handlers are async
- Non-blocking I/O throughout
- Background job execution

### Pydantic Validation
- Request validation automatic
- Response serialization automatic
- OpenAPI schema generation

### Server-Sent Events
- Real-time job updates
- Publish/subscribe pattern
- Multiple clients per job

### Worker Pool
- Configurable concurrency
- Job queue with max size
- Graceful shutdown

### 202 Accepted Pattern
- Long-running operations return immediately
- Client polls or subscribes for updates
- Enables DAG execution without blocking

### Step-Based Progress Tracking
- StepManager tracks logical execution phases
- Progress calculated as (current_step + 1) / total_steps
- Each step transition emits SSE event
- Provides granular visibility without blocking
- Timeout protection prevents runaway jobs
