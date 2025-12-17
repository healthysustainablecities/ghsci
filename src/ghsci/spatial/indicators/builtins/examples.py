from __future__ import annotations

from typing import Any, Dict

from ghsci.api.models import DataType, LayerSpec, ParameterSchema
from ghsci.spatial.indicators.registry import indicator


@indicator(
    id="example_duckdb_pois_count",
    name="Example (DuckDB): POI count",
    description="Example indicator showing DuckDB-first computation with TEMP relations.",
    input_layers={
        "pois": LayerSpec(
            name="pois",
            data_type=DataType.VECTOR,
            crs="EPSG:4326",
            description="Points of interest layer",
        )
    },
    parameters={},
    output_type=DataType.TABLE,
    output_format="json",
    category="Examples",
    tags=["example", "duckdb"],
)
def example_duckdb_pois_count(
    layers: Dict[str, Any], ctx: Any, **kwargs
) -> Dict[str, Any]:
    # DuckDB-first: do aggregation in SQL
    sess = ctx.duckdb.job
    rel = layers["pois"].as_duckdb_relation(sess)
    cnt = sess.execute(f"SELECT COUNT(*) AS n FROM {rel}").fetchone()[0]
    return {"poi_count": int(cnt)}


@indicator(
    id="example_hybrid_duckdb_to_geopandas",
    name="Example (Hybrid): DuckDB filter then GeoPandas",
    description="Example indicator showing DuckDB prefilter then GeoPandas post-processing.",
    input_layers={
        "pois": LayerSpec(
            name="pois",
            data_type=DataType.VECTOR,
            crs="EPSG:4326",
            description="Points of interest layer",
        )
    },
    parameters={
        "limit": ParameterSchema(
            type="number",
            title="Limit",
            description="Max rows to pull into GeoPandas",
            required=False,
            default=1000,
        )
    },
    output_type=DataType.VECTOR,
    output_format="parquet",
    category="Examples",
    tags=["example", "duckdb", "geopandas"],
)
def example_hybrid_duckdb_to_geopandas(
    layers: Dict[str, Any], ctx: Any, limit: float = 1000, **kwargs
):
    # Prefilter in DuckDB, then convert a reduced set to GeoPandas.
    sess = ctx.duckdb.job
    rel = layers["pois"].as_duckdb_relation(sess)

    # Create a TEMP TABLE to materialize the reduced set.
    sess.execute("DROP TABLE IF EXISTS tmp_pois_subset")
    sess.execute(
        "CREATE TEMP TABLE tmp_pois_subset AS SELECT * FROM "
        + rel
        + " WHERE geometry IS NOT NULL LIMIT ?",
        [int(limit)],
    )

    df = sess.execute("SELECT * FROM tmp_pois_subset").fetchdf()

    # Convert to GeoPandas if possible; otherwise return the DataFrame.
    try:
        import geopandas as gpd
        import shapely.wkb

        if "geometry" in df.columns:
            df["geometry"] = df["geometry"].apply(
                lambda x: shapely.wkb.loads(bytes(x)) if x is not None else None
            )
            return gpd.GeoDataFrame(df, geometry="geometry", crs="EPSG:4326")
    except Exception:
        pass

    return df
