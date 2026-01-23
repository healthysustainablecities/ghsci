
## P0 - Security & Configuration

### 1. Security Headers and CORS
- **Objective**: The API security system should provide secure endpoints with environment-based CORS configuration and basic security headers.
- **Files**: `src/ghsci/api/server.py`, `src/ghsci/settings/core_config.py`
- **Tasks**:
  - Implement environment-based CORS configuration (load allowed origins from config)
  - Remove hardcoded CORS origins
  - Add basic security headers (X-Frame-Options, X-Content-Type-Options)
  - Ensure production disallows `"null"` origin

### 2. Request Validation and Size Limits
- **Objective**: The request validation system should prevent DoS attacks by enforcing request size limits and preventing path traversal.
- **Files**: `src/ghsci/api/server.py`, `src/ghsci/api/routes/indicators.py`, `src/ghsci/api/routes/projects.py`
- **Tasks**:
  - Add global request body size limit
  - Implement path traversal protection (validate file paths)
  - Validate file uploads (check file size)

---

## P0 - Observability & Monitoring

### 3. Health Check Endpoints
- **Objective**: The health check system should provide Kubernetes-compatible health checks: liveness, readiness, and startup probes that check critical components (database, cache, job runner).
- **Files**: `src/ghsci/api/routes/status.py`, `src/ghsci/cache/health.py`, `src/ghsci/db/conn.py`
- **Tasks**:
  - Implement liveness probe endpoint (`/health/live`)
  - Implement readiness probe endpoint (`/health/ready`)
  - Implement startup probe endpoint (`/health/startup`)
  - Check database, cache, and job runner health
  - Return structured status (JSON with component status)

### 4. Structured Logging
- **Objective**: The logging system should provide structured logs with correlation IDs, request context (endpoint, method), and response summaries (status, duration). Errors should include full context (stack traces).
- **Files**: `src/ghsci/api/server.py`, `src/ghsci/utils/logging.py`
- **Tasks**:
  - Generate correlation IDs for all requests
  - Add correlation ID middleware (propagate through async context)
  - Add request context to logs (endpoint, HTTP method)
  - Add response summaries to logs (status code, duration)
  - Include full error context (stack traces)

### 5. Distributed Tracing *(Optional)*
- **Objective**: The distributed tracing system should enable basic request tracing across the system (OpenTelemetry) for HTTP requests and indicator execution.
- **Files**: `src/ghsci/api/server.py`, new `src/ghsci/utils/tracing.py`
- **Tasks**:
  - Integrate OpenTelemetry SDK
  - Add HTTP request tracing
  - Add indicator execution tracing
  - Configure trace export (OTLP endpoint)

---

## P1 - Error Handling & Resilience

### 6. Error Response Standardization
- **Objective**: The error handling system should provide consistent error responses with a standardized format including error codes, messages, and correlation IDs.
- **Files**: `src/ghsci/api/server.py`, `src/ghsci/api/exceptions.py`
- **Tasks**:
  - Define standard error response format (error code, message, request ID)
  - Map exceptions to HTTP status codes correctly
  - Include correlation IDs in error responses
  - Add error response middleware (catch all exceptions, format consistently)

### 7. Request Timeout Handling
- **Objective**: The request timeout system should prevent long-running requests from hanging by enforcing configurable timeouts with sensible defaults.
- **Files**: `src/ghsci/api/server.py`
- **Tasks**:
  - Add global timeout configuration with sensible defaults
  - Implement timeout middleware (wrap requests with timeout)
  - Return 504 Gateway Timeout with proper error format on timeout

---

## P1 - API Functionality & Validation

### 8. API Versioning
- **Objective**: The API versioning system should prepare for future API changes by versioning all routes with `/api/v1/` prefix.
- **Files**: `src/ghsci/api/server.py`, all route files
- **Tasks**:
  - Add `/api/v1/` prefix to all existing routes
  - Update route registration to use versioned paths

### 9. Enhanced Request Validation
- **Objective**: The request validation system should validate spatial data inputs properly by checking CRS strings (valid EPSG codes), geometry bounds, and parameter ranges.
- **Files**: `src/ghsci/api/routes/indicators.py`, `src/ghsci/api/services/parameter_validator.py`
- **Tasks**:
  - Validate CRS strings (check valid EPSG codes)
  - Validate geometry bounds (check coordinates within valid ranges)
  - Validate parameter ranges (distance > 0, positive values where required)
  - Add field-level validation error messages

### 10. Pagination
- **Objective**: The pagination system should handle large result sets efficiently by supporting `limit` and `offset` parameters on all list endpoints with default limits.
- **Files**: `src/ghsci/api/routes/jobs.py`, `src/ghsci/api/routes/projects.py`, `src/ghsci/api/routes/indicators.py`
- **Tasks**:
  - Add `limit` and `offset` query parameters to all list endpoints
  - Add default limit configuration
  - Return pagination metadata (total count, has_more)

### 11. Response Caching
- **Objective**: The response caching system should improve API performance with proper caching headers. GET endpoints should have appropriate `Cache-Control` headers (long TTL for static data, no-cache for dynamic data).
- **Files**: All GET endpoints
- **Tasks**:
  - Add `Cache-Control` headers to static endpoints (schemas, indicators list - long TTL)
  - Add `Cache-Control: no-cache` to dynamic endpoints (job status, results)

---

## P2 - API Documentation & Testing

### 12. API Documentation
- **Objective**: The API documentation system should improve API discoverability by providing OpenAPI/Swagger documentation with descriptions and example requests/responses.
- **Files**: `src/ghsci/api/server.py`, all route files
- **Tasks**:
  - Add descriptions to all endpoints
  - Add example requests and responses
  - Document error codes

### 13. API Contract Testing
- **Objective**: The API contract testing system should ensure API contract stability by validating responses against the OpenAPI schema.
- **Files**: New `tests/api/contract/`
- **Tasks**:
  - Validate all API responses against OpenAPI schema
  - Detect breaking changes (removed fields, changed types)
