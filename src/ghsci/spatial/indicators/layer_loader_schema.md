# Hybrid Layer Loader Schema

## Overview

The hybrid loader system for indicator layers allows you to flexibly specify how each input layer is loaded, supporting:

- **Explicit function overrides** (for research, rapid prototyping, or special cases)
- **Config/UI-driven loader selection** (for declarative, reproducible, or user-driven workflows)
- **Provider-based and default logic** (for extensibility and simplicity)

**Loader selection order:**

1. `loader_func` (explicit function)
2. `loader_name` (string, registry lookup)
3. `provider` (string, registry lookup)
4. Registry fallback by (layer name, source type)
5. Default logic by `DataType`

---

## LayerSource Schema

```python
class LayerSource:
    def __init__(
        self,
        source_type: LayerSourceType,   # Enum: FILE, DATABASE, API, SERVICE, etc.
        path: Optional[str] = None,
        connection: Optional[StorageBackend] = None,
        query: Optional[dict] = None,
        service_url: Optional[str] = None,
        loader_func: Optional[Callable] = None,   # Explicit function (code-driven)
        loader_name: Optional[str] = None,        # String identifier (config/UI-driven)
        provider: Optional[str] = None,           # Semantic/provider-based
        **kwargs
    ):
        ...
```

---

## Loader Registry API

```python
# Register a loader for a specific (layer name, source type, provider, loader_name)
register_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    loader_func: Callable,
    provider: Optional[str] = None,
    loader_name: Optional[str] = None
)

# Retrieve a loader from the registry
get_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    provider: Optional[str] = None,
    loader_name: Optional[str] = None
)
```

---

## Loader Selection Logic

```python
def load_layer(self, spec: LayerSpec, source: LayerSource):
    if source.loader_func:
        return source.loader_func(spec, source)
    if source.loader_name:
        loader = get_layer_loader(spec.name, source.source_type, loader_name=source.loader_name)
        if loader:
            return loader(spec, source)
    if source.provider:
        loader = get_layer_loader(spec.name, source.source_type, provider=source.provider)
        if loader:
            return loader(spec, source)
    loader = get_layer_loader(spec.name, source.source_type)
    if loader:
        return loader(spec, source)
    return self._default_load(spec, source)
```

---

## Usage Examples

### Default (DataType-based) Loading

```python
LayerSource(
    source_type=LayerSourceType.FILE,
    path="/data/population.tif"
)
# Uses the default raster loader (e.g., load_raster)
```

---

### Explicit Loader Function (Code-Driven Override)

```python
def custom_population_loader(spec, source):
    # Custom logic for loading population data
    ...

LayerSource(
    source_type=LayerSourceType.SERVICE,
    service_url="https://my-pop-service/api",
    loader_func=custom_population_loader
)
# Uses custom_population_loader regardless of registry/defaults
```

---

### Loader Name (Config/UI-Driven)

```python
register_layer_loader(
    layer_name="population",
    source_type=LayerSourceType.SERVICE,
    loader_func=load_ghs_pop_raster,
    loader_name="ghs-pop"
)

LayerSource(
    source_type=LayerSourceType.SERVICE,
    service_url="https://ghs-pop-api.example.com/query",
    loader_name="ghs-pop"
)
# Uses load_ghs_pop_raster from the registry
```

---

### Provider-Based Loader

```python
register_layer_loader(
    layer_name="landuse",
    source_type=LayerSourceType.SERVICE,
    loader_func=load_corine_landuse,
    provider="corine"
)

LayerSource(
    source_type=LayerSourceType.SERVICE,
    service_url="https://corine-api.example.com/query",
    provider="corine"
)
# Uses load_corine_landuse from the registry
```

---

### Registry Fallback

```python
register_layer_loader(
    layer_name="roads",
    source_type=LayerSourceType.FILE,
    loader_func=load_vector
)

LayerSource(
    source_type=LayerSourceType.FILE,
    path="/data/roads.geojson"
)
# Uses load_vector from the registry
```

---

### Full Example: Indicator Schema with All Options

```python
indicator_schema = IndicatorSchema(
    id="population_density",
    name="Population Density",
    description="Population per unit area",
    input_layers={
        "population": LayerSpec(
            name="population",
            data_type=DataType.RASTER,
            crs="EPSG:4326"
        )
    },
    parameters={},
    output_type=DataType.RASTER,
    output_format="geotiff"
)

layer_source = LayerSource(
    source_type=LayerSourceType.SERVICE,
    service_url="https://ghs-pop-api.example.com/query",
    loader_name="ghs-pop"
)
```

---

## Loader Selection Order

| Priority | Mechanism     | Use Case                        |
|----------|--------------|----------------------------------|
| 1        | loader_func   | Code-driven, per-request         |
| 2        | loader_name   | Config/UI-driven, declarative    |
| 3        | provider      | Semantic/provider-based          |
| 4        | registry      | Common case, by name/type        |
| 5        | default       | DataType-based, last resort      |

---

## Pros

- **Explicit override:** Use `loader_func` for research, debugging, or special cases.
- **Config/UI-driven:** Use `loader_name` for declarative, reproducible, or user-driven workflows.
- **Provider-based:** Use `provider` for semantic or domain-specific selection.
- **Registry fallback:** Register common loaders for standard cases.
- **Default logic:** No config needed for simple, common cases.

---

**This schema gives you maximum flexibility, clarity, and extensibility for both research and production workflows.**
