# Backend Objectives

Core objectives and functionalities of the GHSCI backend system.

---

## Core Objectives

### 1. Indicator Computation Model

**Objective:** Provide a declarative, reproducible system for computing geospatial indicators.

**How it works:**
- Indicators are pure functions: same inputs → same outputs
- Each indicator declares its input layers, parameters, and output type
- The `@indicator` decorator registers indicators with schema validation
- Indicators receive a context object with region, CRS, and configuration
- Computation is isolated from I/O - indicators work on in-memory data

**Key design decisions:**
- Declarative over imperative: indicators describe WHAT they need, not HOW to get it
- Schema validation catches errors before execution
- Output types are explicit (vector, raster, network, table)

**Files:** `spatial/indicators/registry.py`, `spatial/indicators/context.py`, `spatial/indicators/builtins/`

---

### 2. Job Execution Orchestration

**Objective:** Execute indicator computations asynchronously with dependency resolution and progress tracking.

**How it works:**
- Client submits indicator request → receives job_id immediately (202 Accepted)
- Orchestrator resolves prerequisites using topological sort (DAG)
- Scheduler polls for ready tasks (dependencies satisfied)
- Worker pool executes tasks in background threads
- StepManager tracks execution phases and progress
- SSE streams real-time status updates to clients

**Execution flow:**
1. Request received → config snapshot taken (isolation)
2. DAG built from indicator prerequisites
3. Tasks created in DuckDB with dependency tracking
4. Scheduler dequeues ready tasks every 1 second
5. Worker executes with step-based progress:
   - Initialize → Load layers → Compute indicator → Save outputs → Complete
6. StepManager updates status/progress at each phase
7. SSE events emitted for real-time client updates

**Key design decisions:**
- Async execution allows long-running computations without blocking
- Config snapshot ensures reproducibility (no mid-execution changes)
- DAG ordering ensures prerequisites complete before dependents
- Step-based progress provides granular visibility into execution phases
- Timeout protection prevents runaway jobs

**Files:** `api/services/job_executor.py`, `api/services/task_scheduler.py`, `api/services/indicator_job_orchestrator.py`, `api/services/step_manager.py`

---

### 3. Data Source Loading

**Objective:** Unified interface for loading geospatial data from multiple formats and sources.

**How it works:**
- Single `load()` function handles all formats
- Format auto-detection from file extension or explicit format parameter
- Supports: GeoJSON, Shapefile, GeoPackage, GeoParquet, PBF (OSM), GeoTIFF
- Network graphs loaded via OSMnx from place names, bounds, or polygons
- Layers wrapped in `Layer[T]` generic with metadata (CRS, bounds, feature count)

**Loading pipeline:**
1. Detect format from path/extension
2. Select appropriate loader (file, database, or service)
3. Load data into native type (GeoDataFrame, DataArray, Graph)
4. Wrap in Layer with metadata
5. Optionally reproject to target CRS

**Key design decisions:**
- Format abstraction: callers don't need to know file format
- Lazy loading where possible (especially for large files)
- CRS handling is automatic and consistent

**Files:** `spatial/datasources/core.py`, `spatial/datasources/loaders.py`, `spatial/datasources/osmnx_loaders.py`

---

### 4. Artifact Caching

**Objective:** Avoid recomputation by caching indicator results deterministically.

**How it works:**
- Cache key = SHA256(indicator_id + parameters + layer fingerprints + config_hash)
- Same inputs always produce same cache key
- Before execution: check if artifact exists for cache key
- Cache hit: materialize outputs from stored files (fast path)
- Cache miss: compute indicator, save outputs, register artifact

**Storage formats:**
- Vectors → GeoParquet (columnar, efficient)
- Networks → GeoPackage (preserves graph structure)
- Rasters → Cloud-Optimized GeoTIFF (COG)

**Key design decisions:**
- Deterministic keys ensure reproducibility
- No cache invalidation needed - new inputs = new key
- Persistent cache survives server restarts

**Files:** `cache/artifacts.py`, `api/services/run_store.py`

---

### 5. Configuration Management

**Objective:** Project-based configuration with runtime isolation.

**How it works:**
- Each project has a `config.yaml` with region, data paths, parameters
- Configuration validated against Pydantic schema at load time
- At request time: config is snapshotted into run context
- During execution: only snapshot is used (never re-read config.yaml)
- Environment variables configure core settings (paths, timeouts)

**Isolation principle:**
- Config changes during execution don't affect running jobs
- Each run has its own frozen configuration
- Enables reproducible results

**Key design decisions:**
- Snapshot at request time, not at execution time
- Two-level config: user (project) and core (environment)
- Validation catches errors early

**Files:** `settings/config.py`, `settings/loader.py`, `settings/core_config.py`

---

### 6. Region Abstraction

**Objective:** Unified representation of study areas with multiple creation methods.

**How it works:**
- Region represents the geographic boundary of analysis
- Creation methods: place name (geocoding), bounding box, file, GeoDataFrame
- Spatial operations: buffer, clip, transform CRS
- Used to constrain data loading and indicator computation

**Usage patterns:**
- Load only data within region bounds (efficiency)
- Clip outputs to region boundary
- Provide region context to indicators

**Key design decisions:**
- Multiple creation methods for flexibility
- Immutable after creation (thread-safe)
- CRS-aware operations

**Files:** `spatial/region/Region.py`, `spatial/region/RegionFactory.py`

---

### 7. Database Persistence

**Objective:** Reliable storage for orchestration metadata and job state.

**How it works:**
- DuckDB stores: projects, runs, tasks, jobs, artifacts
- Thread-local connections (DuckDB is not thread-safe)
- Writer lock serializes all writes (prevents corruption)
- Reads are concurrent (no lock needed)

**Data model:**
- Project → has many Runs
- Run → has many Tasks (one per indicator in DAG)
- Task → tracks status, dependencies, cache key, job_id
- Job → tracks execution status, progress, outputs, error messages
- Artifact → stores output metadata and file paths

**Key design decisions:**
- Single file database (simple deployment)
- Writer lock over connection pool (correctness over throughput)
- Metadata only in DB, artifacts on filesystem

**Files:** `db/conn.py`, `spatial/storage/backends.py`

---

### 8. Layer Abstraction

**Objective:** Unified interface for working with different spatial data types.

**How it works:**
- `Layer[T]` wraps native types with consistent interface
- Supported types: GeoDataFrame (vector), DataArray (raster), Graph (network), Table
- Metadata includes: CRS, bounds, feature count, schema
- `as_object()` returns the native type for computation

**Benefits:**
- Indicators work with abstract layers, not specific formats
- Metadata always available without loading full data
- Type safety through generics

**Files:** `spatial/layers/core.py`, `spatial/layers/io.py`, `spatial/layers/factory.py`

---

### 9. Step-Based Progress Tracking

**Objective:** Provide granular visibility into job execution phases with consistent status updates.

**How it works:**
- StepManager tracks logical execution steps for each job
- Steps defined upfront: initialize → load layers → compute → save → complete
- Each step transition updates job status, progress percentage, and emits SSE event
- Progress calculated as (current_step_index + 1) / total_steps
- Step durations logged for performance monitoring

**Benefits:**
- Clients see real-time progress (0-100%) during execution
- Consistent status updates across all jobs
- Step-level timing helps identify bottlenecks
- Structured logging captures execution timeline

**Key design decisions:**
- Single coroutine ownership (not thread-safe across tasks)
- Forward-only step progression (prevents regression)
- Automatic status mapping (initializing→running, completed→completed)
- Heartbeat mechanism for long-running operations

**Files:** `api/services/step_manager.py`, `api/services/job_executor.py`

---

## Improvements Needed

### P0 - Critical (Blocks Production)

#### External Data Source Resilience

**Problem:** OSM/Overpass API calls can fail, timeout, or rate-limit.

**Tasks:**
- [ ] Add retry with exponential backoff (3 retries, 1s/2s/4s delays)
- [ ] Add configurable timeout per datasource (default 60s)
- [ ] Handle rate limiting (429 responses) gracefully

---

#### Layer Loading Validation

**Problem:** Invalid layers cause cryptic errors deep in indicator code.

**Tasks:**
- [ ] Validate CRS is parseable
- [ ] Check geometry column exists and has valid geometries
- [ ] Validate required columns exist for indicator input_layers spec

---

#### Job Error Handling

**Problem:** Unhandled exceptions can leave jobs stuck in 'running' state.

**Status:** Partially implemented - StepManager handles failures, but could be more robust.

**Tasks:**
- [x] Always update job status to 'failed' on exception (via StepManager)
- [x] Store exception message in job.error field
- [x] Emit SSE failure event
- [ ] Store full traceback for debugging
- [ ] Add retry logic for transient failures

---

#### Graceful Shutdown

**Problem:** Server shutdown during job execution can corrupt state.

**Tasks:**
- [ ] On shutdown signal, stop accepting new jobs
- [ ] Wait for in-progress jobs to complete (with timeout)
- [ ] Mark incomplete jobs as 'cancelled'

---

### P1 - Important (Production Quality)

#### Query Timeout Enforcement

**Problem:** Runaway queries can block the writer lock indefinitely.

**Tasks:**
- [ ] Add query timeout configuration (default 300s)
- [ ] Log slow queries (>10s) for debugging

---

#### Artifact TTL and Cleanup

**Problem:** Artifacts accumulate on disk forever.

**Tasks:**
- [ ] Add TTL field to artifacts (default 7 days)
- [ ] Background job to delete expired artifacts

---

#### Configuration Validation on Startup

**Problem:** Invalid config causes runtime errors instead of startup failure.

**Tasks:**
- [ ] Fail fast with clear error if invalid at startup
- [ ] Validate region can be resolved
- [ ] Check DuckDB connection can be established

---

#### Indicator Execution Metrics

**Problem:** Limited visibility into indicator performance.

**Status:** StepManager tracks step durations, but metrics collection could be enhanced.

**Tasks:**
- [x] Log execution time for each phase (StepManager tracks step durations)
- [ ] Aggregate metrics per indicator type
- [ ] Warn on slow jobs (>5 minutes)
- [ ] Track memory usage per job
- [ ] Export metrics to monitoring system

---

### P2 - Nice to Have

- Memory limits per job
- Parallel indicator execution (independent DAG branches)
- Job cancellation (stop in-progress jobs)
- Structured logging (JSON format)
- Batch job submission
- Additional export formats (GeoJSON, CSV)
- Job result expiration/cleanup policies
- Performance profiling per indicator
