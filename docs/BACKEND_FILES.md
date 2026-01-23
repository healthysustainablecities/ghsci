# Backend Files Reference

Quick reference for the most important backend files. Organized by criticality.

## Critical Path Files

These files are essential for the system to function. Start here when debugging or extending.

### API Entry Points

| File | Purpose |
|------|---------|
| `api/server.py` | FastAPI app, lifespan management, route mounting |
| `api/routes/indicators.py` | POST /indicators/{id}/run - main entry point |
| `api/routes/jobs.py` | Job status and management |
| `api/routes/results.py` | Result retrieval |

### Job Execution

| File | Purpose |
|------|---------|
| `api/services/job_executor.py` | **Core execution logic** - cache check, layer loading, indicator invocation, output saving |
| `api/services/task_scheduler.py` | DAG scheduling loop - dequeues ready tasks |
| `api/services/job_runner.py` | Worker pool management |
| `api/services/indicator_job_orchestrator.py` | Creates runs/tasks, resolves prerequisites |

### Indicator System

| File | Purpose |
|------|---------|
| `spatial/indicators/registry.py` | `@indicator` decorator, registration, schema validation |
| `spatial/indicators/loaders.py` | `LayerLoaderFactory` - loads layers from file/db/service |
| `spatial/indicators/context.py` | Builds execution context (region, CRS, DuckDB session) |
| `spatial/indicators/builtins/` | Built-in indicator implementations |

### Data Loading

| File | Purpose |
|------|---------|
| `spatial/datasources/core.py` | `load()` - unified loader with format detection |
| `spatial/datasources/loaders.py` | Format-specific loaders (GeoJSON, Shapefile, PBF, etc.) |
| `spatial/datasources/osmnx_loaders.py` | OSMnx network graph loading |

### Persistence

| File | Purpose |
|------|---------|
| `db/conn.py` | DuckDB connection manager (thread-local, writer lock) |
| `cache/artifacts.py` | Artifact serialization (GeoParquet, GeoPackage) |
| `api/services/run_store.py` | Runs/tasks/artifacts table operations |

### Configuration

| File | Purpose |
|------|---------|
| `settings/config.py` | `UserConfig` model (project-specific settings) |
| `settings/loader.py` | YAML loading, project switching |
| `settings/core_config.py` | Environment-driven core config |

---

## Supporting Files

Important but not on the critical execution path.

### API Models

| File | Purpose |
|------|---------|
| `api/models.py` | Pydantic request/response schemas, `LayerSpec`, `ParameterSchema` |
| `api/dependencies.py` | FastAPI dependency injection |
| `api/exceptions.py` | Custom API exceptions |

### Layers

| File | Purpose |
|------|---------|
| `spatial/layers/core.py` | `Layer[T]` generic wrapper |
| `spatial/layers/io.py` | `write_job_outputs()` - saves indicator results |
| `spatial/layers/factory.py` | `as_layer()` - wraps native objects |

### Region

| File | Purpose |
|------|---------|
| `spatial/region/Region.py` | Study area boundary with spatial operations |
| `spatial/region/RegionFactory.py` | Creates Region from config dict |

### Storage

| File | Purpose |
|------|---------|
| `spatial/storage/backends.py` | `MemoryBackend`, `DuckDBBackend` implementations |
| `spatial/storage/registry.py` | Backend registry |

### Utilities

| File | Purpose |
|------|---------|
| `spatial/utils/geometry.py` | Geometry normalization, boundary handling |
| `spatial/utils/pois.py` | POI extraction from OSM |
| `spatial/utils/population.py` | Population raster loading |
| `spatial/utils/sample_points.py` | Sample point generation |

---

## Key Functions Quick Reference

### Starting a job

```python
# api/routes/indicators.py
async def run_indicator(indicator_id, request):
    # 1. Validate
    # 2. Snapshot config
    # 3. Create run via orchestrator
    return {"run_id": ..., "target_job_id": ...}
```

### Executing an indicator

```python
# api/services/job_executor.py
def execute_indicator_worker(task_id):
    # 1. Check artifact cache
    # 2. Load prerequisites
    # 3. Load input layers
    # 4. Build context
    # 5. Call indicator function
    # 6. Save outputs
    # 7. Register artifact
```

### Registering an indicator

```python
# spatial/indicators/registry.py
@indicator(
    id="my_indicator",
    input_layers={"layer1": LayerSpec(...)},
    parameters={"param1": ParameterSchema(...)},
    output_type=DataType.VECTOR,
)
def compute_my_indicator(layers, ctx, **kwargs):
    return result
```

### Loading data

```python
# spatial/datasources/core.py
gdf = load("path/to/file.geojson")  # Auto-detects format
gdf = load("path/to/file.pbf", tags={"amenity": "restaurant"})
graph = load("Turin, Italy", format="osmnx_graph", network_type="walk")
```
