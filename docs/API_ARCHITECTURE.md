# API Architecture and Concepts

## Architecture

The API layer is organized into several key modules:

1. **Server** (`server.py`) - FastAPI app initialization and lifecycle
2. **Routes** (`routes/`) - REST endpoints organized by domain
3. **Services** (`services/`) - Business logic layer
4. **Models** (`models.py`) - Pydantic models for validation
5. **Utils** (`utils/`) - API-specific utilities

## Core Concepts

### Job

A **job** represents a single indicator execution request. Jobs are submitted via the API and executed asynchronously by background workers.

**Job States:**
- `queued`: Job submitted, waiting for worker
- `running`: Job executing
- `completed`: Job finished successfully
- `failed`: Job failed with error
- `cancelled`: Job cancelled by user

**Job Components:**
- `id`: Unique UUID
- `indicator_id`: ID of the indicator being computed
- `param_hash`: Hash of indicator_id + parameters + layers
- `status`: Current state
- `outputs`: List of `OutputArtifact` objects
- `progress`: Optional progress percentage
- `context`: Region/CRS snapshot captured at submission

**Location:** `src/ghsci/api/models.py`, `src/ghsci/api/services/jobs_store.py`

### Run

A **run** represents a group of related indicator executions (DAG). A run can contain multiple tasks (one per indicator) with dependencies.

**Run Components:**
- `run_id`: Unique UUID
- `tasks`: List of tasks (individual indicator executions)
- `context`: Project context snapshot (region, CRS, config)
- `status`: Overall run status

**Location:** `src/ghsci/api/services/run_store.py`

### Task

A **task** is an individual node in a dependency graph (DAG). Each task represents one indicator execution within a run.

**Task Components:**
- `task_id`: Unique UUID
- `indicator_id`: Indicator to execute
- `cache_key`: Deterministic key for caching
- `depends_on`: List of prerequisite task IDs
- `spec`: Task specification (layers, parameters)

**Location:** `src/ghsci/api/services/run_store.py`

### OutputArtifact

An **OutputArtifact** describes a single output file produced by an indicator execution.

**Structure:**
```python
OutputArtifact:
  - kind: DataType (vector, raster, network, table)
  - format: str (parquet, tif, geojson, etc.)
  - ext: str (file extension)
  - path: str (file path)
  - mime: str | None (MIME type)
  - metadata: dict (additional metadata)
```

**Location:** `src/ghsci/api/models.py`

### LayerSource

A **LayerSource** defines where to load spatial data from. It supports multiple source types (file, OSM, population, network).

**Source Types:**
- `file`: Local file path
- `osm`: OSM data (PBF, Overpass)
- `population`: Population raster data
- `network`: Network graph data

**Location:** `src/ghsci/api/models.py`

### Job Runner

The **JobRunner** manages a pool of background workers that execute indicator jobs asynchronously.

**Features:**
- Worker pool with configurable concurrency
- Job queue with max size
- Graceful shutdown handling
- Job cancellation support

**Location:** `src/ghsci/api/services/job_runner.py`

### Task Scheduler

The **TaskScheduler** manages DAG-based task scheduling for multi-indicator runs.

**Features:**
- DAG construction from prerequisites
- Topological sorting
- Task dependency resolution
- Cache-aware scheduling

**Location:** `src/ghsci/api/services/task_scheduler.py`

### Job Stream

The **JobStream** provides Server-Sent Events (SSE) for real-time job status updates.

**Features:**
- Real-time status updates
- Progress notifications
- Error notifications
- Multiple subscribers per job

**Location:** `src/ghsci/api/services/job_stream.py`

## Module Goals

### Server (`server.py`)

**Goal**: Initialize FastAPI application, configure middleware, and manage application lifecycle.

**Key Responsibilities:**
- FastAPI app creation
- CORS middleware configuration
- Lifespan management (startup/shutdown)
- Job runner initialization
- Task scheduler initialization
- Database migration execution

### Routes (`routes/`)

**Goal**: Provide REST endpoints organized by domain.

**Route Modules:**
- **indicators.py**: Indicator listing, schema, execution
- **jobs.py**: Job status, cancellation, history
- **projects.py**: Project CRUD operations
- **results.py**: Result file access
- **tiles.py**: Map tile serving
- **mvt/**: Mapbox Vector Tiles endpoints
- **vectors/**: Vector data endpoints
- **sse.py**: Server-Sent Events for real-time updates
- **status.py**: Health check endpoints
- **settings.py**: Settings management
- **geocoding.py**: Geocoding endpoints

### Services (`services/`)

**Goal**: Provide business logic layer for API operations.

**Service Modules:**
- **job_executor.py**: Core indicator execution engine
- **job_runner.py**: Background worker pool manager
- **task_scheduler.py**: DAG-based task scheduling
- **indicator_job_orchestrator.py**: Coordinates multi-indicator runs
- **indicator_run_planner.py**: Plans execution order from prerequisites
- **indicator_layer_loading.py**: Loads spatial data layers
- **jobs_service.py**: Job persistence and queries
- **jobs_store.py**: Database operations for jobs
- **results_service.py**: Result file management
- **run_store.py**: Run and task persistence
- **artifact_loader.py**: Artifact loading and materialization
- **indicator_cache_keys.py**: Cache key generation
- **parameter_validator.py**: Parameter validation
- **projects_service.py**: Project management
- **job_status.py**: Job status updates
- **job_stream.py**: SSE stream management
- **step_manager.py**: Step-based progress tracking

### Models (`models.py`)

**Goal**: Provide Pydantic models for request/response validation.

**Key Models:**
- `RunIndicatorRequest`: Indicator execution request
- `JobResponse`: Job status response
- `IndicatorSchema`: Indicator schema definition
- `LayerSource`: Layer source definition
- `OutputArtifact`: Output artifact description
- `ProjectResponse`: Project information

### Utils (`utils/`)

**Goal**: Provide API-specific utility functions.

**Utility Modules:**
- **datetime_utils.py**: Datetime handling
- **job_utils.py**: Job-related utilities
- **names.py**: Name generation and validation
- **project_init.py**: Project initialization
- **serialization.py**: Data serialization

## Request Flow

### Indicator Execution Request

1. **Request**: `POST /indicators/{id}/run`
2. **Validation**: Pydantic models validate request
3. **Planning**: `indicator_run_planner.py` creates execution plan
4. **Orchestration**: `indicator_job_orchestrator.py` creates run and tasks
5. **Scheduling**: `task_scheduler.py` enqueues tasks
6. **Execution**: `job_runner.py` picks up task, `job_executor.py` executes
7. **Updates**: `job_stream.py` sends SSE updates
8. **Completion**: Results available via `/results/{job_id}`

### Job Status Request

1. **Request**: `GET /jobs/{id}`
2. **Query**: `jobs_store.py` queries database
3. **Response**: `JobResponse` with current status and outputs

### Results Request

1. **Request**: `GET /results/{job_id}`
2. **Load**: `results_service.py` loads job outputs
3. **Materialize**: `artifact_loader.py` materializes artifacts
4. **Response**: File download or metadata

## Key Design Patterns

### Async/Await

The API uses async/await throughout for non-blocking I/O:
- FastAPI async route handlers
- Async job execution
- Async database operations
- Async SSE streaming

### Dependency Injection

FastAPI dependency injection for:
- Database connections
- Settings access
- User authentication (placeholder)
- Request validation

### Pydantic Validation

All requests and responses use Pydantic models:
- Automatic validation
- Type conversion
- Schema generation (OpenAPI)
- Error messages

### Server-Sent Events (SSE)

Real-time updates via SSE:
- Job status changes
- Progress updates
- Error notifications
- Multiple subscribers per job

### Background Job Processing

Asynchronous job execution:
- Worker pool pattern
- Job queue with max size
- Graceful shutdown
- Job cancellation
