## Indicator author HOWTO

This project uses an **industry-standard indicator execution model**:

- The **request/spec** defines *what* to compute (declared input layers + parameters).
- The **runtime context** (`IndicatorContext`) provides *how* to compute (DuckDB sessions, scratch space, cached intermediates).
- Input layers are passed as **lazy handles** (`LayerHandle`). You choose whether to operate in DuckDB/Arrow or GeoPandas.

### 1) Minimal indicator skeleton

```python
from __future__ import annotations

from typing import Any, Dict

from ghsci.api.models import DataType, LayerSpec, ParameterSchema
from ghsci.spatial.indicators.registry import indicator


@indicator(
    id="my_indicator",
    name="My Indicator",
    description="Example skeleton",
    input_layers={
        "pois": LayerSpec(name="pois", data_type=DataType.VECTOR, crs="EPSG:4326"),
    },
    parameters={
        "limit": ParameterSchema(type="number", required=False, default=1000),
    },
    output_type=DataType.TABLE,
    output_format="json",
)
def my_indicator(layers: Dict[str, Any], ctx: Any, limit: float = 1000, **kwargs):
    pois = layers["pois"]  # LayerHandle

    # Small/medium: GeoPandas
    gdf = pois.as_geodataframe()
    return {"n": int(min(len(gdf), int(limit)))}
```

### 2) DuckDB-first computation with TEMP tables (ephemeral intermediates)

Use the job-scoped DuckDB session for intermediates:

```python
sess = ctx.duckdb.job
pois_rel = layers["pois"].as_duckdb_relation(sess)

# Create temp intermediate
sess.execute("DROP TABLE IF EXISTS tmp_pois")
sess.execute(f"CREATE TEMP TABLE tmp_pois AS SELECT * FROM {pois_rel} WHERE geometry IS NOT NULL")

cnt = sess.execute("SELECT COUNT(*) FROM tmp_pois").fetchone()[0]
return {"poi_count": int(cnt)}
```

**Why this is safe**
- The session is job-scoped, so TEMP objects cannot collide across jobs.
- No intermediate tables are written into the project DB.

### 3) Using `ctx.temp` for scratch files (ephemeral)

```python
sess = ctx.duckdb.job
rel = layers["pois"].as_duckdb_relation(sess)

scratch_path = ctx.temp.path("pois_subset.parquet")
# Spill a subset to parquet
sess.execute(
    "COPY (SELECT * FROM " + rel + " LIMIT ?) TO ? (FORMAT PARQUET)",
    [10000, str(scratch_path)],
)

# Re-read
subset_rel = sess.execute("SELECT * FROM read_parquet(?)", [str(scratch_path)])
```

### 4) Reusable intermediates with `ctx.cache.get_or_compute`

Use this when an intermediate is expensive and deterministic:

```python
subset = ctx.cache.get_or_compute(
    name="pois_subset",
    inputs={"pois": layers["pois"]},
    params={"limit": 50000},
    compute=lambda: layers["pois"].as_geodataframe().head(50000),
    materialize_as="geoparquet",
)

# subset is a LayerHandle backed by a cached GeoParquet file
sess = ctx.duckdb.job
subset_rel = subset.as_duckdb_relation(sess)
```

Notes:
- Cache keys include indicator id + intermediate name + input fingerprints + params.
- `inputs` values may be layer handles (preferred for data layers) or primitive identifiers (e.g. strings, numbers, tuples, dicts); non-layer values are normalized via a stable JSON representation and included in the cache key.
- Cached files are written under `<artifacts_dir>/intermediate/`.

### 5) Hybrid pattern: DuckDB prefilter then GeoPandas post-processing

```python
sess = ctx.duckdb.job
rel = layers["pois"].as_duckdb_relation(sess)

sess.execute("DROP TABLE IF EXISTS tmp")
sess.execute("CREATE TEMP TABLE tmp AS SELECT * FROM " + rel + " LIMIT ?", [1000])

df = sess.execute("SELECT * FROM tmp").fetchdf()

# Convert a reduced dataset to GeoPandas if needed
import geopandas as gpd
import shapely.wkb

df["geometry"] = df["geometry"].apply(lambda x: shapely.wkb.loads(bytes(x)) if x is not None else None)
return gpd.GeoDataFrame(df, geometry="geometry", crs="EPSG:4326")
```

### Conventions and guardrails

- **Do not read global config.yaml** inside indicators. Use only `layers` and `ctx.run_context`.
- **Do not write into the project DB during indicator execution**. Treat it as read-only.
- Prefer **DuckDB/Arrow** for large joins/filters/aggregations; convert to GeoPandas only after you’ve reduced the data.
- Use **TEMP tables/views** or `ctx.temp` for ephemeral work; use `ctx.cache.get_or_compute` for deterministic reuse.
