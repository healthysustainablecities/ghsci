# Backend Objectives

Comprehensive list of features and improvements for the GHSCI backend. Organized by importance - most critical items first.

---

## P0 - Critical (Blocks Production Use)

### 1. External Data Source Resilience

**Problem:** OSM/Overpass API calls can fail, timeout, or rate-limit. Currently no retry logic.

**Files:** `spatial/datasources/overpass_loaders.py`, `spatial/datasources/osmnx_loaders.py`

**Tasks:**
- [ ] Add retry with exponential backoff (3 retries, 1s/2s/4s delays)
- [ ] Add configurable timeout per datasource (default 60s)
- [ ] Log retry attempts and final failures
- [ ] Handle rate limiting (429 responses) gracefully

**Acceptance:** External API failures don't crash jobs; they retry and eventually fail gracefully with clear error message.

---

### 2. Layer Loading Validation

**Problem:** Invalid layers (wrong CRS, corrupt geometry, missing columns) cause cryptic errors deep in indicator code.

**Files:** `spatial/indicators/loaders.py`, `spatial/layers/io.py`

**Tasks:**
- [ ] Validate CRS is parseable (valid EPSG or WKT)
- [ ] Check geometry column exists and has valid geometries
- [ ] Validate required columns exist for indicator input_layers spec
- [ ] Return clear error: "Layer 'population' missing required column 'value'"
- [ ] Validate geometry types match expected (point vs polygon)

**Acceptance:** Invalid layers fail fast at load time with actionable error messages.

---

### 3. Job Execution Error Handling

**Problem:** Unhandled exceptions in indicators can leave jobs stuck in 'running' state.

**Files:** `api/services/job_executor.py`

**Tasks:**
- [x] Wrap indicator execution in try/except (partial)
- [x] Job timeout enforcement (implemented)
- [ ] Always update job status to 'failed' on exception
- [ ] Store exception message and traceback in job.error field
- [ ] Emit SSE failure event
- [ ] Include indicator ID and parameters in error context

**Acceptance:** No jobs stuck in 'running' state; all failures are recorded and visible.

---

### 4. Graceful Shutdown

**Problem:** Server shutdown during job execution can corrupt state or lose work.

**Files:** `api/server.py`, `api/services/job_runner.py`

**Tasks:**
- [ ] On shutdown signal, stop accepting new jobs
- [ ] Wait for in-progress jobs to complete (with timeout)
- [ ] Mark incomplete jobs as 'cancelled' not 'running'
- [ ] Clean up temporary files on shutdown

**Acceptance:** Server can be restarted without orphaned jobs or corrupt state.

---

## P1 - Important (Production Quality)

### 5. Query Timeout Enforcement

**Problem:** Runaway DuckDB queries can block the writer lock indefinitely.

**Files:** `db/conn.py`, `spatial/storage/backends.py`

**Tasks:**
- [ ] Add query timeout configuration (default 300s)
- [ ] Enforce timeout on all DuckDB queries
- [ ] Log slow queries (>10s) for debugging
- [ ] Cancel queries that exceed timeout

**Acceptance:** No single query can block the system indefinitely.

---

### 6. Artifact TTL and Cleanup

**Problem:** Artifacts accumulate on disk forever, eventually exhausting storage.

**Files:** `cache/artifacts.py`, `api/services/run_store.py`

**Tasks:**
- [ ] Add TTL field to artifacts (default 7 days)
- [ ] Background job to delete expired artifacts
- [ ] Log cleanup actions
- [ ] Configurable retention policy per artifact type

**Acceptance:** Disk usage stays bounded; old artifacts automatically cleaned.

---

### 7. Configuration Validation on Startup

**Problem:** Invalid config.yaml causes runtime errors instead of startup failure.

**Files:** `settings/loader.py`, `settings/config.py`

**Tasks:**
- [x] Pydantic schema validation (implemented)
- [ ] Fail fast with clear error if invalid at startup
- [ ] Validate region can be resolved (file exists, place is geocodable)
- [ ] Validate all file paths exist
- [ ] Check DuckDB connection can be established

**Acceptance:** Invalid config fails at startup with actionable error, not at runtime.

---

### 8. Indicator Execution Metrics

**Problem:** No visibility into indicator performance for optimization.

**Files:** `api/services/job_executor.py`

**Tasks:**
- [ ] Log execution time for each phase (layer loading, computation, saving)
- [ ] Log total job duration
- [ ] Warn on slow jobs (>5 minutes by default)
- [ ] Track memory usage during execution
- [ ] Record metrics to database for historical analysis

**Acceptance:** Performance bottlenecks are visible in logs.

---

### 9. Project Cascade Deletion

**Problem:** Deleting a project leaves orphaned jobs, artifacts, and cache entries.

**Files:** `api/routes/projects.py`, `api/services/run_store.py`

**Tasks:**
- [ ] Delete all jobs for that project
- [ ] Delete all artifacts for those jobs
- [ ] Delete cache entries referencing the project
- [ ] Soft delete with recovery period (optional)

**Acceptance:** Deleting a project cleans up all related data.

---

### 10. API Error Response Standardization

**Problem:** Error responses are inconsistent across endpoints.

**Files:** `api/exceptions.py`, all route handlers

**Tasks:**
- [ ] Define standard error response schema (code, message, details, request_id)
- [ ] Centralized exception handler
- [ ] Include request context in errors for debugging
- [ ] Distinguish client errors (4xx) from server errors (5xx)

**Acceptance:** All errors follow the same format with actionable information.

---

### 11. Health Check Endpoint

**Problem:** No way to verify system health for load balancers or monitoring.

**Files:** `api/routes/status.py`

**Tasks:**
- [ ] `/health` endpoint with component status
- [ ] Check DuckDB connectivity
- [ ] Check disk space availability
- [ ] Check worker pool status
- [ ] Report version and uptime

**Acceptance:** Load balancers can determine if instance is healthy.

---

### 12. Input Sanitization and Validation

**Problem:** User-provided paths and parameters could be malicious.

**Files:** `api/routes/`, `spatial/indicators/loaders.py`

**Tasks:**
- [ ] Sanitize file paths (prevent path traversal)
- [ ] Validate parameter types and ranges
- [ ] Limit string lengths
- [ ] Reject unexpected fields in requests

**Acceptance:** Malformed inputs are rejected with clear errors; no security vulnerabilities.

---

## P2 - Nice to Have (Quality of Life)

### 13. Memory Limits per Job

**Problem:** Single job can exhaust system memory causing OOM.

**Tasks:**
- [ ] Monitor memory usage during execution
- [ ] Configurable memory limit per job
- [ ] Fail job gracefully if limit exceeded

---

### 14. Parallel Indicator Execution

**Problem:** Indicators in a DAG run sequentially; independent indicators could run in parallel.

**Tasks:**
- [ ] Identify independent tasks in DAG
- [ ] Execute independent tasks concurrently
- [ ] Configurable parallelism level

---

### 15. Result Pagination

**Problem:** Large result sets returned in single response.

**Tasks:**
- [ ] Add limit/offset parameters
- [ ] Include total count and pagination metadata
- [ ] Cursor-based pagination for large datasets

---

### 16. Job Cancellation

**Problem:** No way to cancel a running or queued job.

**Tasks:**
- [ ] `DELETE /jobs/{id}` or `POST /jobs/{id}/cancel`
- [ ] Stop execution of running job
- [ ] Mark as 'cancelled' status

---

### 17. Structured Logging

**Problem:** Logs are unstructured, hard to parse and aggregate.

**Tasks:**
- [ ] JSON log format option
- [ ] Consistent field names (job_id, indicator_id, duration_ms)
- [ ] Request ID propagation

---

### 18. Rate Limiting

**Problem:** No protection against excessive requests.

**Tasks:**
- [ ] Configurable rate limits per endpoint
- [ ] Per-client rate limiting (by IP or API key)
- [ ] Return 429 with Retry-After header

---

### 19. API Versioning

**Problem:** No mechanism for breaking API changes.

**Tasks:**
- [ ] Version prefix in URL (/api/v1/, /api/v2/)
- [ ] Deprecation headers for old versions

---

### 20. Batch Job Submission

**Problem:** Running same indicator for multiple regions requires multiple requests.

**Tasks:**
- [ ] Accept array of parameter sets
- [ ] Return batch_id with individual job_ids
- [ ] Batch status endpoint

---

### 21. Data Export Formats

**Problem:** Results only available in native format.

**Tasks:**
- [x] GeoParquet storage (implemented)
- [x] GeoPackage storage (implemented)
- [ ] GeoJSON export for vectors
- [ ] CSV export for tables

---

### 22. Caching Statistics Endpoint

**Problem:** No visibility into cache hit rates and efficiency.

**Tasks:**
- [ ] Cache hit/miss counts
- [ ] Cache size (count and bytes)

---

## P3 - Future Vision (Long-term Goals)

### 23. Plugin System for Custom Indicators

Adding indicators requires modifying core code. Allow dynamic plugin loading.

---

### 24. Multi-User Support

No user isolation or access control. Add authentication and project permissions.

---

### 25. Webhook Notifications

Clients must poll for job completion. Add webhook delivery for completion events.

---

### 26. Job Scheduling

Jobs can only be run immediately. Add scheduled and recurring jobs.

---

### 27. Distributed Execution

Single machine limits throughput. Add separate worker processes with job queue.

---

### 28. Data Source Registry

Data sources hardcoded in configuration. Add dynamic registration via API.

---

### 29. Indicator Versioning

Indicator changes break reproducibility. Add semantic versioning for indicators.

---

## Not Planned (Explicitly Rejected)

| Feature | Reason |
|---------|--------|
| GraphQL API | REST is sufficient; adds complexity |
| Real-time result streaming | SSE job updates sufficient |
| Automatic cache invalidation | Cache keys are deterministic |
| Multi-database support | Single DuckDB file is sufficient |
| Database migrations framework | Schema is stable |
| Kubernetes-native deployment | Docker Compose sufficient for current scale |

---

## Implemented Features (Reference)

Core functionality that has been completed and is working.

### Async Job Execution System

The backend uses an asynchronous job execution model with 202 Accepted responses.

- [x] POST endpoints return 202 with job_id for async processing
- [x] Background worker pool executes jobs
- [x] Job status tracking (queued, running, completed, failed)
- [x] SSE (Server-Sent Events) for real-time job updates
- [x] Job timeout with configurable duration via CoreConfig

**Files:** `api/services/job_executor.py`, `api/services/job_runner.py`, `api/routes/jobs.py`

---

### DAG-Based Prerequisite Resolution

Indicators can declare dependencies on other indicators, executed in topological order.

- [x] `prerequisites` field in indicator decorator
- [x] Topological sort for execution order
- [x] Task dependency tracking in DuckDB
- [x] Scheduler loop processes ready tasks

**Files:** `api/services/indicator_job_orchestrator.py`, `api/services/task_scheduler.py`

---

### Indicator Registry System

Declarative indicator registration with schema validation.

- [x] `@indicator` decorator for registration
- [x] Input layer specifications (LayerSpec)
- [x] Parameter schemas with validation
- [x] Output type declarations

**Files:** `spatial/indicators/registry.py`, `api/models.py`

---

### Multi-Format Layer Loading

Unified data loading for multiple geospatial formats.

- [x] Auto-detection of file format
- [x] GeoJSON, Shapefile, GeoPackage, GeoParquet support
- [x] PBF (OSM) format with tag filtering
- [x] Raster formats (GeoTIFF)
- [x] OSMnx network graph loading

**Files:** `spatial/datasources/core.py`, `spatial/datasources/loaders.py`, `spatial/datasources/osmnx_loaders.py`

---

### Artifact Caching System

Deterministic caching of indicator results to avoid recomputation.

- [x] SHA256-based cache keys (indicator + params + layer fingerprints)
- [x] GeoParquet storage for vectors
- [x] GeoPackage storage for networks
- [x] Fast cache hit path (materialize without recomputation)

**Files:** `cache/artifacts.py`, `api/services/run_store.py`

---

### Configuration Management

Project-based configuration with runtime isolation.

- [x] YAML-based configuration (config.yaml)
- [x] Pydantic schema validation (UserConfig)
- [x] Configuration snapshot at request time
- [x] Environment-driven core config (CoreConfig)

**Files:** `settings/config.py`, `settings/loader.py`, `settings/core_config.py`

---

### Region Abstraction

Study area boundary with multiple creation methods and spatial operations.

- [x] Create from place name (geocoding)
- [x] Create from bounding box
- [x] Create from file (GeoJSON, Shapefile)
- [x] CRS transformation and buffering

**Files:** `spatial/region/Region.py`, `spatial/region/RegionFactory.py`

---

### Database Backend

DuckDB-based persistence for orchestration metadata.

- [x] Thread-local connections (DuckDB thread safety)
- [x] Writer lock for serialized writes
- [x] Projects, runs, tasks, jobs, artifacts tables

**Files:** `db/conn.py`, `spatial/storage/backends.py`

---

### REST API

FastAPI-based REST endpoints for all operations.

- [x] Indicator submission and status
- [x] Job management (list, get, cancel)
- [x] Results retrieval
- [x] Project management
- [x] OpenAPI documentation (auto-generated)

**Files:** `api/routes/`, `api/server.py`

---

### Built-in Indicators

Core indicators for urban health and sustainability metrics.

- [x] Network statistics (connectivity metrics)
- [x] Population density
- [x] Distance to closest POI (WIP)

**Files:** `spatial/indicators/builtins/`

---

## Implementation Notes

1. **One PR per objective** - Keep changes focused and reviewable
2. **Add tests** - Each objective should have at least one test
3. **Update docs** - Update BACKEND_FILES.md if adding new files
4. **Log changes** - Use structured logging with context (job_id, indicator_id)
