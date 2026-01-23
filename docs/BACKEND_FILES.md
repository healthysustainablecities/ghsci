# Backend Files Reference

Quick reference for the most important backend files. Organized by core objective.

---

## 1. Indicator Computation

| File | Purpose |
|------|---------|
| `spatial/indicators/registry.py` | `@indicator` decorator, registration, schema validation |
| `spatial/indicators/context.py` | Builds execution context (region, CRS, config) |
| `spatial/indicators/builtins/` | Built-in indicator implementations |

---

## 2. Job Execution Orchestration

| File | Purpose |
|------|---------|
| `api/services/job_executor.py` | **Core execution logic** - cache check, layer loading, indicator invocation, output saving |
| `api/services/task_scheduler.py` | DAG scheduling loop - dequeues ready tasks every 1s |
| `api/services/job_runner.py` | Worker pool management |
| `api/services/indicator_job_orchestrator.py` | Creates runs/tasks, resolves prerequisites (topological sort) |
| `api/services/step_manager.py` | Step-based progress tracking, status updates, SSE event emission |

---

## 3. Data Source Loading

| File | Purpose |
|------|---------|
| `spatial/datasources/core.py` | `load()` - unified loader with format detection |
| `spatial/datasources/loaders.py` | Format-specific loaders (GeoJSON, Shapefile, GeoParquet, PBF) |
| `spatial/datasources/osmnx_loaders.py` | OSMnx network graph loading |
| `spatial/indicators/loaders.py` | `LayerLoaderFactory` - loads layers from file/db/service |

---

## 4. Artifact Caching

| File | Purpose |
|------|---------|
| `cache/artifacts.py` | Artifact serialization (GeoParquet, GeoPackage, COG) |
| `api/services/run_store.py` | Runs/tasks/artifacts table operations |

---

## 5. Configuration Management

| File | Purpose |
|------|---------|
| `settings/config.py` | `UserConfig` model (project-specific settings) |
| `settings/loader.py` | YAML loading, project switching, config snapshot |
| `settings/core_config.py` | Environment-driven core config (paths, timeouts) |

---

## 6. Region Abstraction

| File | Purpose |
|------|---------|
| `spatial/region/Region.py` | Study area boundary with spatial operations |
| `spatial/region/RegionFactory.py` | Creates Region from config dict |

---

## 7. Database Persistence

| File | Purpose |
|------|---------|
| `db/conn.py` | DuckDB connection manager (thread-local, writer lock) |
| `spatial/storage/backends.py` | `MemoryBackend`, `DuckDBBackend` implementations |

---

## 8. Layer Abstraction

| File | Purpose |
|------|---------|
| `spatial/layers/core.py` | `Layer[T]` generic wrapper |
| `spatial/layers/io.py` | `write_job_outputs()` - saves indicator results |
| `spatial/layers/factory.py` | `as_layer()` - wraps native objects |

---

## 9. Step-Based Progress Tracking

| File | Purpose |
|------|---------|
| `api/services/step_manager.py` | `StepManager` - tracks execution phases, updates progress, emits SSE events |
| `api/services/job_status.py` | Job status updates and SSE event publishing |
| `api/services/job_executor.py` | Uses StepManager throughout execution lifecycle |

---

## Utilities

| File | Purpose |
|------|---------|
| `spatial/utils/geometry.py` | Geometry normalization, boundary handling |
| `spatial/utils/pois.py` | POI extraction from OSM |
| `spatial/utils/population.py` | Population raster loading |
| `spatial/utils/sample_points.py` | Sample point generation |
| `spatial/utils/osmnx.py` | OSMnx helper functions |

---

## Key Functions Quick Reference

### Executing an indicator

```python
# api/services/job_executor.py
async def execute_indicator_worker(job_id, indicator_id):
    # 1. Initialize StepManager (track progress)
    # 2. Check artifact cache
    # 3. Load prerequisites
    # 4. Load input layers (with progress updates)
    # 5. Build context
    # 6. Call indicator function
    # 7. Save outputs
    # 8. Register artifact
    # StepManager updates status/progress at each phase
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

### Tracking job progress

```python
# api/services/step_manager.py
stepper = StepManager(
    job_id=job_id,
    steps=["initializing", "loading_layers", "computing", "saving", "completed"],
    indicator=indicator_id
)
await stepper.next_step("initializing", message="Starting execution")
await stepper.next_step("loading_layers", message="Loading input data")
# Progress automatically calculated and SSE events emitted
```
