# API Objectives

Core objectives and functionalities of the GHSCI API layer.

---

## Core Objectives

### 1. Request Handling and Validation

**Objective:** Process incoming requests with proper validation and error handling.

**How it works:**
- All requests validated via Pydantic models
- Type conversion and schema validation automatic
- Invalid requests return structured error responses
- Request context (correlation ID) propagated through execution

**Key design decisions:**
- Pydantic for all request/response validation
- Fail fast on invalid input
- Consistent error response format

**Files:** `api/models.py`, `api/exceptions.py`, `api/services/parameter_validator.py`

---

### 2. Job Submission and Orchestration

**Objective:** Accept indicator execution requests and orchestrate their execution.

**How it works:**
- Client submits indicator request with parameters and layer sources
- Request validated, config snapshot taken
- Orchestrator resolves prerequisites (DAG)
- Tasks created in database with dependency tracking
- 202 Accepted returned immediately with job_id

**Submission flow:**
1. Validate indicator exists and parameters match schema
2. Snapshot current config (isolation)
3. Plan execution order (topological sort of prerequisites)
4. Create run and task records in DuckDB
5. Create job records for each task
6. Enqueue tasks to scheduler
7. Return job_id(s) to client

**Key design decisions:**
- Async submission (202 pattern) for long-running computations
- Config snapshot ensures reproducibility
- DAG-based prerequisite resolution

**Files:** `api/services/indicator_job_orchestrator.py`, `api/services/indicator_run_planner.py`, `api/services/task_scheduler.py`

---

### 3. Background Job Execution

**Objective:** Execute indicator jobs asynchronously in background workers with step-based progress tracking.

**How it works:**
- Worker pool picks up tasks from scheduler queue
- Each worker executes one task at a time
- StepManager tracks execution phases and progress
- Execution: initialize → check cache → load layers → compute → save outputs
- Status and progress updates emitted via SSE throughout execution
- Timeout protection prevents runaway jobs
- Graceful shutdown waits for running jobs

**Execution phases:**
1. Initialize StepManager (define execution steps)
2. Check artifact cache (fast path if hit)
3. Load prerequisite outputs
4. Load input layers from sources (with progress updates)
5. Build execution context (region, CRS)
6. Call indicator function
7. Save outputs to filesystem
8. Register artifact in cache
9. StepManager updates status/progress at each phase

**Key design decisions:**
- Worker pool with configurable concurrency
- Job queue with max size to prevent overload
- Step-based progress provides granular visibility
- Timeout protection (configurable via CoreConfig)
- Graceful shutdown handling

**Files:** `api/services/job_executor.py`, `api/services/job_runner.py`, `api/services/step_manager.py`

---

### 4. Real-time Status Updates

**Objective:** Provide real-time job status updates to clients via Server-Sent Events with step-based progress.

**How it works:**
- Client subscribes to SSE stream for job updates
- StepManager publishes status changes during execution phases
- Events: step transitions, progress updates, completion, failure
- Multiple subscribers supported per job
- Progress calculated from step progression (0-100%)

**Event types:**
- `status`: Job state changed (queued → running → completed/failed)
- `step`: Current execution phase (initializing, loading_layers, computing, saving, completed)
- `progress`: Progress percentage update (0.0-1.0)
- `message`: Human-readable status message
- `error`: Error occurred (with error message)
- `complete`: Job finished with outputs

**Key design decisions:**
- SSE over WebSocket (simpler, HTTP-based)
- Publish/subscribe pattern for multiple clients
- Events include full job state (status, step, progress, outputs)
- Step-based progress provides granular visibility
- StepManager is single source of truth for status updates

**Files:** `api/services/job_stream.py`, `api/services/job_status.py`, `api/services/step_manager.py`, `api/routes/sse.py`

---

### 5. Result Delivery

**Objective:** Provide access to completed job outputs.

**How it works:**
- Client requests results by job_id
- Service loads output artifacts from database
- Files served from filesystem or materialized on demand
- Multiple output formats supported (GeoParquet, GeoPackage, GeoTIFF)

**Output formats:**
- Vectors → GeoParquet
- Networks → GeoPackage
- Rasters → Cloud-Optimized GeoTIFF

**Key design decisions:**
- Outputs stored on filesystem, metadata in database
- Lazy materialization where possible
- Direct file serving for efficiency

**Files:** `api/services/results_service.py`, `api/services/artifact_loader.py`, `api/routes/results.py`

---

### 6. Project Management

**Objective:** Manage projects with their configurations.

**How it works:**
- Projects contain configuration (region, data paths, parameters)
- CRUD operations via API
- Project config used as context for indicator execution
- Config snapshot taken at job submission time

**Key design decisions:**
- Projects are isolated containers for work
- Config changes don't affect running jobs
- Soft delete with recovery option (future)

**Files:** `api/services/projects_service.py`, `api/routes/projects.py`

---

## Improvements Needed

### P0 - Critical

#### Request Validation and Security
- [ ] Add request body size limits
- [ ] Implement path traversal protection
- [ ] Add basic security headers

#### Health Check Endpoints
- [ ] Implement liveness probe (`/health/live`)
- [ ] Implement readiness probe (`/health/ready`)
- [ ] Check database and job runner health

---

### P1 - Important

#### Error Response Standardization
- [ ] Define standard error format (code, message, request_id)
- [ ] Map exceptions to HTTP status codes consistently
- [ ] Include correlation IDs in errors

#### Structured Logging
- [ ] Generate correlation IDs for requests
- [ ] Add request context to logs
- [ ] Include response summaries (status, duration)

#### Request Timeout Handling
- [x] Add configurable request timeouts (job execution timeouts via CoreConfig)
- [ ] Add configurable HTTP request timeouts
- [ ] Return 504 on timeout with proper format

---

### P2 - Nice to Have

- Pagination for list endpoints
- Response caching headers
- Enhanced API documentation
- API contract testing
