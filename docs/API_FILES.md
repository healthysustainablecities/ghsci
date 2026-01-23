# API Files Reference

## Server (`src/ghsci/api/`)

#### `server.py`
**Purpose**: FastAPI application initialization, middleware configuration, and lifespan management.

**Key Functions:**
- `lifespan()`: Application lifespan context manager (startup/shutdown)
- FastAPI app creation and configuration
- CORS middleware setup
- Job runner initialization
- Task scheduler initialization
- Database migration execution
- Graceful shutdown handling

## Routes (`src/ghsci/api/routes/`)

#### `indicators.py`
**Purpose**: Indicator-related API endpoints.

**Key Endpoints:**
- `GET /indicators`: List all available indicators
- `GET /indicators/{indicator_id}`: Get indicator by ID
- `GET /indicators/{indicator_id}/schema`: Get indicator schema
- `POST /indicators/{indicator_id}/run`: Execute indicator

**Key Functions:**
- `list_indicators()`: List all indicators
- `get_indicator()`: Get indicator by ID
- `get_indicator_schema()`: Get indicator schema
- `run_indicator()`: Execute indicator job

#### `jobs.py`
**Purpose**: Job-related API endpoints.

**Key Endpoints:**
- `GET /jobs`: List all jobs (with optional status filter)
- `GET /jobs/{job_id}`: Get job by ID
- `POST /jobs/{job_id}/cancel`: Cancel job
- `GET /jobs/{job_id}/logs`: Get job logs

**Key Functions:**
- `list_jobs()`: List jobs with optional filtering
- `get_job()`: Get job by ID
- `cancel_job()`: Cancel running job
- `get_job_logs()`: Get job execution logs

#### `projects.py`
**Purpose**: Project-related API endpoints.

**Key Endpoints:**
- `GET /projects`: List all projects
- `POST /projects`: Create new project
- `GET /projects/{project_id}`: Get project by ID
- `PUT /projects/{project_id}`: Update project
- `DELETE /projects/{project_id}`: Delete project

**Key Functions:**
- `list_projects()`: List all projects
- `create_project()`: Create new project
- `get_project()`: Get project by ID
- `update_project()`: Update project
- `delete_project()`: Delete project

#### `results.py`
**Purpose**: Result file access endpoints.

**Key Endpoints:**
- `GET /results/{job_id}`: Get result files for job
- `GET /results/{job_id}/{output_name}`: Download specific output file

**Key Functions:**
- `get_results()`: Get result files for job
- `download_output()`: Download specific output file

#### `tiles.py`
**Purpose**: Map tile serving endpoints.

**Key Endpoints:**
- Tile serving for visualization

**Key Functions:**
- Tile generation and serving functions

#### `mvt/`
**Purpose**: Mapbox Vector Tiles (MVT) endpoints.

**Files:**
- `router.py`: MVT route definitions
- `service.py`: MVT tile generation service
- `cql2.py`: CQL2 query parsing
- `formats.py`: Format handling
- `models.py`: MVT-related models
- `path_validator.py`: Path validation for MVT requests

#### `vectors/`
**Purpose**: Vector data endpoints.

**Files:**
- `router.py`: Vector route definitions
- `service.py`: Vector data service
- `readers.py`: Vector data readers
- `helpers.py`: Helper functions
- `utils.py`: Utility functions
- `dependencies.py`: Route dependencies

#### `sse.py`
**Purpose**: Server-Sent Events (SSE) for real-time job updates.

**Key Endpoints:**
- `GET /sse/jobs`: SSE stream for job updates

**Key Functions:**
- `stream_job_updates()`: Stream job updates via SSE

#### `status.py`
**Purpose**: Health check endpoints.

**Key Endpoints:**
- `GET /status`: Basic status check

**Key Functions:**
- `status_check()`: Basic health check

#### `settings.py`
**Purpose**: Settings management endpoints.

**Key Endpoints:**
- Settings-related endpoints

**Key Functions:**
- Settings management functions

#### `geocoding.py`
**Purpose**: Geocoding endpoints.

**Key Endpoints:**
- Geocoding-related endpoints

**Key Functions:**
- Geocoding functions

## Services (`src/ghsci/api/services/`)

#### `job_executor.py`
**Purpose**: Core indicator execution engine.

**Key Functions:**
- `execute_indicator_worker()`: Background worker that executes indicator job end-to-end
- `_execute_indicator_job()`: Internal indicator execution logic
- `_load_prerequisite_computed_objects()`: Load prerequisite artifacts
- `_record_artifact_for_task()`: Record artifact outputs for task

#### `job_runner.py`
**Purpose**: Background worker pool manager for job execution.

**Key Classes:**
- `JobRunner`: Manages worker pool and job queue

**Key Methods:**
- `start()`: Start worker pool
- `stop()`: Stop worker pool gracefully
- `enqueue()`: Enqueue job for execution
- `cancel_job()`: Cancel job

#### `task_scheduler.py`
**Purpose**: DAG-based task scheduling for multi-indicator runs.

**Key Classes:**
- `TaskScheduler`: Manages task scheduling and execution

**Key Methods:**
- `start()`: Start task scheduler
- `stop()`: Stop task scheduler
- `enqueue()`: Enqueue task for execution

#### `indicator_job_orchestrator.py`
**Purpose**: Coordinates multi-indicator runs with dependency resolution.

**Key Classes:**
- `IndicatorJobOrchestrator`: Orchestrates indicator execution

**Key Methods:**
- `submit_run()`: Submit multi-indicator run
- Dependency resolution and task creation

#### `indicator_run_planner.py`
**Purpose**: Plans execution order from prerequisites.

**Key Functions:**
- `plan_indicator_run()`: Plan execution order for indicators
- Topological sorting of dependencies

#### `indicator_layer_loading.py`
**Purpose**: Loads spatial data layers for indicator execution.

**Key Functions:**
- `load_indicator_layers_with_progress()`: Load layers with progress tracking
- Layer loading from various sources

#### `jobs_service.py`
**Purpose**: High-level job service for business logic.

**Key Classes:**
- `JobsService`: High-level job operations

**Key Methods:**
- Job creation, status updates, queries

#### `jobs_store.py`
**Purpose**: Database operations for jobs.

**Key Classes:**
- `JobStore`: Database store for jobs

**Key Methods:**
- `create_job()`: Create job record
- `get_job()`: Get job by ID
- `update_job()`: Update job record
- `list_jobs()`: List jobs with filtering

#### `run_store.py`
**Purpose**: Run and task persistence in DuckDB.

**Key Classes:**
- `RunStore`: Database store for runs and tasks
- `RunRow`: Run database row
- `TaskRow`: Task database row
- `ArtifactRow`: Artifact database row

**Key Methods:**
- `create_run()`: Create run record
- `create_task()`: Create task record
- `get_artifact()`: Get artifact by cache key
- `record_artifact()`: Record artifact
- `get_tasks_by_ids()`: Get tasks by IDs

#### `results_service.py`
**Purpose**: Result file management service.

**Key Functions:**
- Result file access and management

#### `artifact_loader.py`
**Purpose**: Artifact loading and materialization.

**Key Functions:**
- `load_computed_object()`: Load computed object from artifact
- `materialize_outputs()`: Materialize outputs to directory

#### `indicator_cache_keys.py`
**Purpose**: Cache key generation for indicators.

**Key Functions:**
- `generate_cache_key()`: Generate deterministic cache key
- Cache key components and hashing

#### `parameter_validator.py`
**Purpose**: Parameter validation for indicators.

**Key Classes:**
- `ParameterValidator`: Validates indicator parameters

**Key Methods:**
- Parameter validation against schemas

#### `projects_service.py`
**Purpose**: Project management service.

**Key Classes:**
- `ProjectsService`: Project operations

**Key Methods:**
- Project CRUD operations

#### `job_status.py`
**Purpose**: Job status update management.

**Key Functions:**
- `update_job_record()`: Update job record in database
- `emit_job_update()`: Emit job update via SSE stream

#### `job_stream.py`
**Purpose**: Server-Sent Events stream management.

**Key Classes:**
- `JobStream`: Manages SSE streams for job updates

**Key Methods:**
- `publish()`: Publish job update
- `subscribe()`: Subscribe to job updates

#### `step_manager.py`
**Purpose**: Step-based progress tracking.

**Key Classes:**
- `StepManager`: Manages execution steps and progress

**Key Methods:**
- Step tracking and progress updates

#### `job_logs.py`
**Purpose**: Job log management.

**Key Functions:**
- Job log storage and retrieval

#### `job_paths_resolver.py`
**Purpose**: Resolve job paths from job ID.

**Key Functions:**
- `resolve_job_paths_from_job_id()`: Resolve job directory paths

#### `indicators_service.py`
**Purpose**: Indicator service for business logic.

**Key Classes:**
- `IndicatorsService`: High-level indicator operations

**Key Methods:**
- `list_indicators()`: List all indicators
- `get_indicator()`: Get indicator by ID

## Models (`src/ghsci/api/models.py`)

#### `models.py`
**Purpose**: Pydantic models for request/response validation.

**Key Models:**
- `RunIndicatorRequest`: Indicator execution request
- `RunIndicatorResponse`: Indicator execution response
- `JobResponse`: Job status response
- `IndicatorSchema`: Indicator schema definition
- `LayerSource`: Layer source definition
- `LayerSpec`: Layer specification
- `OutputArtifact`: Output artifact description
- `ProjectResponse`: Project information
- `DataType`: Enum for data types (vector, raster, network, table)
- `LayerSourceType`: Enum for layer source types

## Utils (`src/ghsci/api/utils/`)

#### `datetime_utils.py`
**Purpose**: Datetime handling utilities.

**Key Functions:**
- Datetime conversion and formatting functions

#### `job_utils.py`
**Purpose**: Job-related utility functions.

**Key Functions:**
- Job utility functions

#### `names.py`
**Purpose**: Name generation and validation.

**Key Functions:**
- Name generation and validation functions

#### `project_init.py`
**Purpose**: Project initialization utilities.

**Key Functions:**
- Project initialization functions

#### `serialization.py`
**Purpose**: Data serialization utilities.

**Key Functions:**
- `stable_json_sha256()`: Generate stable JSON hash
- Serialization functions

## Other Files

#### `dependencies.py`
**Purpose**: FastAPI dependency injection functions.

**Key Functions:**
- `get_current_user()`: Get current user (placeholder for auth)
- Dependency functions for routes

#### `exceptions.py`
**Purpose**: API-specific exceptions.

**Key Classes:**
- `APIException`: Base API exception
- `IndicatorNotFoundError`: Indicator not found
- `JobEnqueueError`: Job enqueue error
- Other API-specific exceptions

#### `__init__.py`
**Purpose**: API module initialization.

**Key Exports:**
- Module exports and initialization
