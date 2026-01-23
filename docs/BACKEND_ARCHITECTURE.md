# Backend Architecture

## Overview

The GHSCI backend is a **FastAPI-based async job execution system** for computing geospatial indicators. It follows a producer-consumer pattern with DAG-based dependency resolution and multi-layer caching.

```
┌─────────────────────────────────────────────────────────────────────┐
│                         FastAPI Server                               │
│  POST /indicators/{id}/run  →  202 Accepted (async)                 │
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
├── api/                    # HTTP API (entry point)
│   ├── server.py          # FastAPI app + lifespan
│   ├── routes/            # Endpoint handlers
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

## Core Concepts

### 1. Indicator

A computation function that processes spatial layers and produces results.

```python
@indicator(
    id="population_density",
    name="Population Density",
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

**Location:** `src/ghsci/spatial/indicators/registry.py`

### 2. Layer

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

**Location:** `src/ghsci/spatial/layers/core.py`

### 3. Artifact

A cached computation result, persisted to disk.

```python
Artifact:
  cache_key: str       # SHA256(indicator_id + params + layers)
  outputs: list        # [OutputArtifact(format, path, mime_type)]
  pointer: dict        # GeoParquet/GeoPackage metadata for fast loading
```

**Storage formats:**
- GeoDataFrame → GeoParquet
- NetworkX Graph → GeoPackage
- Raster → Cloud-Optimized GeoTIFF (COG)

**Location:** `src/ghsci/cache/artifacts.py`

### 4. Region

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

**Location:** `src/ghsci/spatial/region/Region.py`

## Execution Flow

### Request → Result

```
1. POST /indicators/{id}/run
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
   ├── Check artifact cache by cache_key
   │   ├── HIT: Materialize outputs → done (fast path)
   │   └── MISS: Continue...
   ├── Load prerequisite artifacts
   ├── Load input layers (file/db/service)
   ├── Build context (region, CRS, sample_points)
   ├── Execute indicator function
   ├── Save outputs (Parquet/GeoPackage/COG)
   └── Register artifact in cache

5. Result Available
   └── GET /results/{job_id} → outputs
```

### Configuration Isolation (Critical Pattern)

**Problem:** Config changes during execution break dependent indicators.

**Solution:** Snapshot config at request time, never read config.yaml during execution.

```python
# routes/indicators.py - ONE-TIME LOAD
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
tasks (task_id, run_id, indicator_id, cache_key, depends_on[], status)
jobs (id, indicator_id, status, outputs, progress, error, timestamps)

-- Caching
artifacts (artifact_id, cache_key UNIQUE, indicator_id, outputs, pointer)
```

**Connection model:**
- Thread-local connections (DuckDB is not thread-safe)
- Writer lock serializes all writes
- Reads can be concurrent

**Location:** `src/ghsci/db/conn.py`

## Caching Architecture

**Two-layer system:**

| Layer | Purpose | Storage | Lifetime |
|-------|---------|---------|----------|
| Artifact Cache | Indicator results | GeoParquet files | Persistent |
| Namespace Cache | Layer loading, intermediate | SQLite/files | Per-process |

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

## API Endpoints

### Core Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/v1/indicators/{id}/run` | Submit indicator job (202 async) |
| GET | `/api/v1/indicators` | List available indicators |
| GET | `/api/v1/indicators/{id}/schema` | Get indicator schema |
| GET | `/api/v1/jobs/{job_id}` | Get job status |
| GET | `/api/v1/results/{job_id}` | Get job outputs |

### Supporting Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET/POST | `/api/v1/projects` | Project management |
| GET | `/api/v1/status` | Health check |
| GET | `/api/v1/sse/job/{job_id}` | Real-time job updates (SSE) |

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
- Cache invalidation via cache_key change

### 4. Layer Abstraction
- Unified interface for vector/raster/network/table
- Lazy loading via LayerHandle
- Automatic CRS reprojection

### 5. Configuration Snapshot
- Config frozen at request time
- Execution isolated from config changes
- Reproducible results

## File Locations

| Component | Location |
|-----------|----------|
| FastAPI app | `api/server.py` |
| Route handlers | `api/routes/` |
| Job execution | `api/services/job_executor.py` |
| DAG scheduler | `api/services/task_scheduler.py` |
| Indicator registry | `spatial/indicators/registry.py` |
| Built-in indicators | `spatial/indicators/builtins/` |
| Layer loading | `spatial/indicators/loaders.py` |
| Data sources | `spatial/datasources/` |
| Artifact cache | `cache/artifacts.py` |
| DB connections | `db/conn.py` |
| Configuration | `settings/` |
