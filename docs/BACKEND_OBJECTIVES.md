# Backend Objectives

Comprehensive list of improvements and features for the GHSCI backend. Organized by priority with clear acceptance criteria.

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
- [ ] Wrap indicator execution in try/except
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
- [ ] Validate config.yaml against Pydantic schema at startup
- [ ] Fail fast with clear error if invalid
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

**Files:** `api/services/job_executor.py`

**Tasks:**
- [ ] Monitor memory usage during execution
- [ ] Configurable memory limit per job
- [ ] Fail job gracefully if limit exceeded
- [ ] Log memory high-water mark

**Acceptance:** No single job can crash the system with OOM.

---

### 14. Parallel Indicator Execution

**Problem:** Indicators in a DAG run sequentially; independent indicators could run in parallel.

**Files:** `api/services/task_scheduler.py`

**Tasks:**
- [ ] Identify independent tasks in DAG
- [ ] Execute independent tasks concurrently
- [ ] Configurable parallelism level
- [ ] Resource-aware scheduling

**Acceptance:** Independent indicators run in parallel, reducing total execution time.

---

### 15. Result Pagination

**Problem:** Large result sets returned in single response.

**Files:** `api/routes/results.py`, `api/routes/jobs.py`

**Tasks:**
- [ ] Add limit/offset parameters
- [ ] Include total count and pagination metadata
- [ ] Default page size with configurable max
- [ ] Cursor-based pagination for large datasets

**Acceptance:** Large result sets can be fetched incrementally.

---

### 16. Job Cancellation

**Problem:** No way to cancel a running or queued job.

**Files:** `api/routes/jobs.py`, `api/services/job_executor.py`

**Tasks:**
- [ ] `DELETE /jobs/{id}` or `POST /jobs/{id}/cancel`
- [ ] Stop execution of running job
- [ ] Remove from queue if queued
- [ ] Mark as 'cancelled' status
- [ ] Clean up partial outputs

**Acceptance:** Users can cancel jobs they no longer need.

---

### 17. Structured Logging

**Problem:** Logs are unstructured, hard to parse and aggregate.

**Files:** All modules

**Tasks:**
- [ ] JSON log format option
- [ ] Consistent field names (job_id, indicator_id, duration_ms)
- [ ] Log levels configuration
- [ ] Request ID propagation
- [ ] Correlation ID for related operations

**Acceptance:** Logs can be ingested by log aggregation systems.

---

### 18. Rate Limiting

**Problem:** No protection against excessive requests.

**Files:** `api/server.py`, `api/middleware/`

**Tasks:**
- [ ] Configurable rate limits per endpoint
- [ ] Per-client rate limiting (by IP or API key)
- [ ] Return 429 with Retry-After header
- [ ] Exempt health check endpoints

**Acceptance:** System protected from request flooding.

---

### 19. API Versioning

**Problem:** No mechanism for breaking API changes.

**Files:** `api/server.py`, `api/routes/`

**Tasks:**
- [ ] Version prefix in URL (/api/v1/, /api/v2/)
- [ ] Support multiple versions simultaneously
- [ ] Deprecation headers for old versions
- [ ] Version documentation

**Acceptance:** Breaking changes can be introduced without breaking existing clients.

---

### 20. Indicator Discovery and Documentation

**Problem:** No programmatic way to discover indicators and their schemas.

**Files:** `api/routes/indicators.py`

**Tasks:**
- [ ] `GET /indicators` with filtering and search
- [ ] Full schema with input/output types
- [ ] Example requests and responses
- [ ] Prerequisite graph visualization
- [ ] OpenAPI specification

**Acceptance:** Developers can discover and understand indicators programmatically.

---

### 21. Batch Job Submission

**Problem:** Running same indicator for multiple regions requires multiple requests.

**Files:** `api/routes/indicators.py`, `api/services/indicator_job_orchestrator.py`

**Tasks:**
- [ ] Accept array of parameter sets
- [ ] Return batch_id with individual job_ids
- [ ] Batch status endpoint
- [ ] Parallel execution within batch

**Acceptance:** Multiple indicator runs can be submitted in single request.

---

### 22. Data Export Formats

**Problem:** Results only available in native format.

**Files:** `api/routes/results.py`, `spatial/layers/io.py`

**Tasks:**
- [ ] GeoJSON export for vectors
- [ ] CSV export for tables
- [ ] GeoTIFF export for rasters
- [ ] Format negotiation via Accept header
- [ ] Coordinate transformation on export

**Acceptance:** Results can be downloaded in common formats.

---

### 23. Caching Statistics Endpoint

**Problem:** No visibility into cache hit rates and efficiency.

**Files:** `api/routes/status.py`, `cache/artifacts.py`

**Tasks:**
- [ ] Cache hit/miss counts
- [ ] Cache size (count and bytes)
- [ ] Most frequently accessed artifacts
- [ ] Cache age distribution

**Acceptance:** Operators can monitor and tune cache performance.

---

## P3 - Future Vision (Long-term Goals)

### 24. Plugin System for Custom Indicators

**Problem:** Adding indicators requires modifying core code.

**Tasks:**
- [ ] Define indicator plugin interface
- [ ] Dynamic loading from plugin directory
- [ ] Plugin validation and sandboxing
- [ ] Plugin versioning

**Acceptance:** Users can add custom indicators without modifying core.

---

### 25. Multi-User Support

**Problem:** No user isolation or access control.

**Tasks:**
- [ ] User authentication (OAuth, API keys)
- [ ] Project ownership and permissions
- [ ] Resource quotas per user
- [ ] Audit logging

**Acceptance:** Multiple users can use the system with data isolation.

---

### 26. Webhook Notifications

**Problem:** Clients must poll for job completion.

**Tasks:**
- [ ] Register webhook URL per job
- [ ] Deliver completion/failure events
- [ ] Retry failed deliveries
- [ ] Signature for webhook verification

**Acceptance:** Clients notified of job completion without polling.

---

### 27. Job Scheduling

**Problem:** Jobs can only be run immediately.

**Tasks:**
- [ ] Schedule jobs for future execution
- [ ] Recurring job schedules (cron-like)
- [ ] Schedule management API
- [ ] Timezone support

**Acceptance:** Jobs can be scheduled for specific times or recurring.

---

### 28. Distributed Execution

**Problem:** Single machine limits throughput and availability.

**Tasks:**
- [ ] Separate API and worker processes
- [ ] Job queue (Redis/RabbitMQ)
- [ ] Multiple worker instances
- [ ] Shared artifact storage

**Acceptance:** System can scale horizontally for higher throughput.

---

### 29. Data Source Registry

**Problem:** Data sources hardcoded in configuration.

**Tasks:**
- [ ] Database of registered data sources
- [ ] Metadata (schema, bounds, update frequency)
- [ ] Dynamic registration via API
- [ ] Source health monitoring

**Acceptance:** Data sources can be managed dynamically.

---

### 30. Indicator Versioning

**Problem:** Indicator changes break reproducibility.

**Tasks:**
- [ ] Version indicators with semantic versioning
- [ ] Pin indicator version in requests
- [ ] Keep multiple versions available
- [ ] Migration guides for breaking changes

**Acceptance:** Old results can be reproduced; breaking changes managed.

---

## Not Planned (Explicitly Rejected)

These were considered but rejected as over-engineering for the current stage:

| Feature | Reason |
|---------|--------|
| GraphQL API | REST is sufficient; adds complexity |
| Real-time result streaming | SSE job updates sufficient; streaming adds complexity |
| Automatic cache invalidation | Cache keys are deterministic; manual invalidation sufficient |
| Multi-database support | Single DuckDB file is simpler and sufficient |
| Database migrations framework | Schema is stable; manual migrations sufficient |
| Kubernetes-native deployment | Docker Compose sufficient for current scale |

---

## Implementation Notes

When implementing these objectives:

1. **One PR per objective** - Keep changes focused and reviewable
2. **Add tests** - Each objective should have at least one test
3. **Update docs** - Update BACKEND_FILES.md if adding new files
4. **Log changes** - Use structured logging with context (job_id, indicator_id)
5. **Consider backwards compatibility** - Avoid breaking API changes

---

## Current Status

| Objective | Status | PR |
|-----------|--------|-----|
| 1. External Data Resilience | Not started | - |
| 2. Layer Loading Validation | Not started | - |
| 3. Job Error Handling | Partial | - |
| 4. Graceful Shutdown | Partial | - |
| 5. Query Timeout | Not started | - |
| 6. Artifact TTL | Not started | - |
| 7. Config Validation | Not started | - |
| 8. Execution Metrics | Not started | - |
| 9. Project Cascade Deletion | Not started | - |
| 10. API Error Standardization | Not started | - |
| 11. Health Check Endpoint | Not started | - |
| 12. Input Sanitization | Not started | - |
| 13-30. P2/P3 Objectives | Not started | - |
