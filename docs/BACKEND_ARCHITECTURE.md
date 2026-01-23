# Backend Architecture

## Overview

The GHSCI backend is a **job execution system** for computing geospatial indicators. It follows a producer-consumer pattern with DAG-based dependency resolution and deterministic caching.

```
┌─────────────────────────────────────────────────────────────────────┐
│                         Server                                       │
│  Request received  →  202 Accepted (async)                          │
└─────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Orchestration Layer                               │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐          │
│  │ RunStore     │    │ TaskScheduler│    │ JobRunner    │          │
│  │ (metadata)   │───▶│ (DAG loop)   │───▶│ (workers)    │          │
│  └──────────────┘    └──────────────┘    └──────────────┘          │
└─────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Execution Layer                                   │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐          │
│  │ LayerLoader  │───▶│ Indicator    │───▶│ Artifact     │          │
│  │ Factory      │    │ Registry     │    │ Cache        │          │
│  └──────────────┘    └──────────────┘    └──────────────┘          │
│         │                    │                    │                  │
│         └────────────────────┴────────────────────┘                 │
│                              │                                       │
│                    ┌─────────▼──────────┐                           │
│                    │  StepManager      │                           │
│                    │  (progress/SSE)   │                           │
│                    └───────────────────┘                           │
└─────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Persistence Layer                                 │
│  ┌──────────────┐    ┌──────────────┐                               │
│  │ DuckDB       │    │ File System  │                               │
│  │ (metadata)   │    │ (artifacts)  │                               │
│  └──────────────┘    └──────────────┘                               │
└─────────────────────────────────────────────────────────────────────┘
```

## Module Structure

```
src/ghsci/
├── api/                    # Entry point
│   ├── server.py          # App + lifespan
│   └── services/          # Business logic
│
├── spatial/               # Geospatial processing
│   ├── indicators/        # Indicator system
│   ├── datasources/       # Data loading
│   ├── layers/            # Layer abstraction
│   ├── region/            # Study area
│   └── utils/             # Spatial utilities
│
├── cache/                 # Caching system
├── db/                    # Database connections
└── settings/              # Configuration
```

## Execution Flow

```
1. Request Received
   ├── Validate indicator exists
   ├── Validate parameters against schema
   ├── Snapshot config.yaml (NEVER read again during execution)
   └── Return 202 Accepted + run_id

2. DAG Planning (indicator_job_orchestrator.py)
   ├── Resolve prerequisites (topological sort)
   ├── Create task records in DuckDB
   └── Each task has: indicator_id, params, depends_on[]

3. Scheduler Loop (task_scheduler.py, every 1s)
   ├── Query tasks WHERE status='queued'
   ├── Check dependencies satisfied
   └── Enqueue ready tasks to JobRunner

4. Job Execution (job_executor.py)
   ├── Initialize StepManager (track progress through phases)
   ├── Check artifact cache by cache_key
   │   ├── HIT: Materialize outputs → done (fast path)
   │   └── MISS: Continue...
   ├── Load prerequisite artifacts
   ├── Load input layers (file/db/service) [with progress updates]
   ├── Build context (region, CRS, sample_points)
   ├── Execute indicator function
   ├── Save outputs (Parquet/GeoPackage/COG)
   ├── Register artifact in cache
   └── StepManager updates: status, progress, SSE events

5. Result Available
   └── Outputs can be retrieved via job_id
```

## Core Concepts

### Indicator

A computation function that processes spatial layers and produces results.

```python
@indicator(
    id="population_density",
    input_layers={
        "population": LayerSpec(name="population", data_type=DataType.RASTER)
    },
    parameters={
        "resolution": ParameterSchema(type="number", default=100)
    },
    output_type=DataType.RASTER,
    prerequisites=[]  # Optional: other indicators to run first
)
def compute_population_density(layers: dict, ctx: Any, **kwargs) -> xr.DataArray:
    pop = layers["population"].as_object()
    # ... computation ...
    return result
```

**Key points:**
- Registered via `@indicator` decorator
- Receives `layers` dict with `LayerHandle` objects
- Receives `ctx` with region, config, sample_points
- Returns native object (GeoDataFrame, DataArray, Graph)
- Can declare `prerequisites` for DAG ordering

### Layer

A wrapper around spatial data with metadata.

```python
Layer[T]:
  data: T              # GeoDataFrame | DataArray | Graph | Table
  metadata: dict       # CRS, bounds, feature_count, etc.
  kind: str            # "vector" | "raster" | "network" | "table"
  name: str | None
```

**Layer types:**
| Kind | Native Type | Use Case |
|------|-------------|----------|
| vector | GeoDataFrame | Points, lines, polygons |
| raster | xarray.DataArray | Gridded data (population, elevation) |
| network | NetworkX Graph | Transportation networks |
| table | PyArrow Table | Tabular data |

### Artifact

A cached computation result, persisted to disk.

```python
Artifact:
  cache_key: str       # SHA256(indicator_id + params + layers + config)
  outputs: list        # [OutputArtifact(format, path, mime_type)]
  pointer: dict        # GeoParquet/GeoPackage metadata for fast loading
```

**Storage formats:**
- GeoDataFrame → GeoParquet
- NetworkX Graph → GeoPackage
- Raster → Cloud-Optimized GeoTIFF (COG)

### Region

A study area boundary with spatial operations.

```python
# Creation methods
Region.from_place("Turin, Italy")           # Geocoding
Region.from_bounds(7.5, 44.9, 7.8, 45.1)   # Bounding box
Region.from_file("boundary.geojson")        # File
Region.from_geodataframe(gdf)               # GeoDataFrame

# Operations
region.to_crs("EPSG:32632")
region.buffer(1000)  # meters
region.bounds        # (minx, miny, maxx, maxy)
```

### StepManager

Tracks logical execution phases and provides progress updates.

```python
stepper = StepManager(
    job_id="job-123",
    steps=["initializing", "loading_layers", "computing", "saving", "completed"],
    indicator="population_density"
)

await stepper.next_step("initializing", message="Starting job")
await stepper.next_step("loading_layers", message="Loading input data")
# Progress: 2/5 = 40%, status: "running"
# SSE event emitted automatically

await stepper.next_step("completed", message="Job finished")
# Progress: 100%, status: "completed"
```

**Key points:**
- Forward-only progression (prevents regression)
- Automatic progress calculation: (step_index + 1) / total_steps
- Status mapping: initializing→running, completed→completed, failed→failed
- SSE events emitted on each step transition
- Step durations logged for performance monitoring
- Single coroutine ownership (not thread-safe)

## Configuration Isolation

**Problem:** Config changes during execution break dependent indicators.

**Solution:** Snapshot config at request time, never read config.yaml during execution.

```python
# Request time - ONE-TIME LOAD
state = reload_settings()
user_config = state.user.model_dump(mode="json")
run_context = {"user_config": user_config, ...}

# job_executor.py - USE SNAPSHOT ONLY
run_ctx = store.get_run_context(task.run_id)
cfg = run_ctx.get("user_config")  # ← Never reads config.yaml
```

## Database Schema

Single DuckDB file for orchestration metadata:

```sql
-- Projects
projects (id, name, description, config, created_at)

-- Execution tracking
runs (run_id, project_id, indicator_id, status, context, created_at)
tasks (task_id, run_id, indicator_id, cache_key, depends_on[], status, job_id)
jobs (id, indicator_id, status, outputs, progress, error, step, timestamps)

-- Caching
artifacts (artifact_id, cache_key UNIQUE, indicator_id, outputs, pointer)
```

**Connection model:**
- Thread-local connections (DuckDB is not thread-safe)
- Writer lock serializes all writes
- Reads can be concurrent

## Caching Architecture

**Cache key generation:**
```python
cache_key = SHA256(
    indicator_id +
    sorted(parameters) +
    sorted(layer_fingerprints) +
    config_hash
)
```

**Fast path:** If artifact exists for cache_key, materialize outputs without recomputation.

## Key Design Decisions

### 1. Async Job Submission (202 Pattern)
- Indicators can take minutes to hours
- Client submits, gets job_id, polls or subscribes to SSE
- Enables DAG execution without blocking

### 2. DAG-Based Prerequisites
- Indicators can depend on other indicators
- Topological sort determines execution order
- Prerequisites cached and reused

### 3. Deterministic Caching
- Same inputs = same cache_key = reuse result
- No recomputation for identical requests
- No cache invalidation needed - new inputs = new key

### 4. Layer Abstraction
- Unified interface for vector/raster/network/table
- Lazy loading via LayerHandle
- Automatic CRS reprojection

### 5. Configuration Snapshot
- Config frozen at request time
- Execution isolated from config changes
- Reproducible results

### 6. Step-Based Progress Tracking
- StepManager tracks logical execution phases
- Progress calculated as (current_step + 1) / total_steps
- Each step transition emits SSE event with status/progress
- Step durations logged for performance monitoring
- Provides granular visibility without blocking execution

### 7. Timeout Protection
- Job execution wrapped in configurable timeout (default from CoreConfig)
- Prevents runaway jobs from blocking worker pool indefinitely
- Timeout failures marked as 'failed' with clear error message
- Timeout duration configurable per environment
