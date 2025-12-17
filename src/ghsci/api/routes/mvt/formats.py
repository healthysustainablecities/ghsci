"""Output format handlers for MVT features endpoint.

Adapted from fast-geoparquet-features format handlers.
Supports GeoJSON, GeoJSONSeq (streaming), CSV, and Parquet output.
"""

import json
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import geopandas as gpd
from fastapi.responses import StreamingResponse

from .models import OutputFormat


def format_features(
    gdf: gpd.GeoDataFrame, format_type: OutputFormat, filename: Optional[str] = None
) -> Tuple[Any, Dict[str, str]]:
    """Format GeoDataFrame according to requested output format.

    Args:
        gdf: GeoDataFrame to format
        format_type: Desired output format
        filename: Optional filename for downloads

    Returns:
        Tuple of (response_data, headers_dict)
    """
    if gdf.empty:
        return _format_empty_response(format_type)

    if format_type == OutputFormat.GEOJSON:
        return _format_geojson(gdf, filename)
    elif format_type == OutputFormat.GEOJSONSEQ:
        return _format_geojsonseq(gdf, filename)
    elif format_type == OutputFormat.CSV:
        return _format_csv(gdf, filename)
    elif format_type == OutputFormat.PARQUET:
        return _format_parquet(gdf, filename)
    else:
        raise ValueError(f"Unsupported format: {format_type}")


def _format_empty_response(format_type: OutputFormat) -> Tuple[Any, Dict[str, str]]:
    """Return empty response for given format."""
    if format_type == OutputFormat.GEOJSON:
        data = {"type": "FeatureCollection", "features": []}
        content_type = "application/geo+json"
    elif format_type == OutputFormat.CSV:
        data = ""
        content_type = "text/csv"
    else:
        # For streaming formats, return empty collection
        data = {"type": "FeatureCollection", "features": []}
        content_type = "application/geo+json"

    return data, {"Content-Type": content_type}


def _format_geojson(
    gdf: gpd.GeoDataFrame, filename: Optional[str] = None
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Format as GeoJSON FeatureCollection."""
    # Convert to WGS84 if needed
    if str(gdf.crs) != "EPSG:4326":
        gdf = gdf.to_crs("EPSG:4326")

    # Convert to GeoJSON
    geojson_str = gdf.to_json()
    data = json.loads(geojson_str)

    headers = {"Content-Type": "application/geo+json"}
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}.geojson"'

    return data, headers


def _format_geojsonseq(
    gdf: gpd.GeoDataFrame, filename: Optional[str] = None
) -> Tuple[StreamingResponse, Dict[str, str]]:
    """Format as GeoJSONSeq (streaming newline-delimited GeoJSON)."""

    def generate_features() -> Iterator[str]:
        # Convert to WGS84 if needed
        if str(gdf.crs) != "EPSG:4326":
            working_gdf = gdf.to_crs("EPSG:4326")
        else:
            working_gdf = gdf

        # Convert each feature to GeoJSON and yield as line
        for _, row in working_gdf.iterrows():
            feature = {
                "type": "Feature",
                "geometry": row.geometry.__geo_interface__,
                "properties": {
                    col: row[col]
                    for col in working_gdf.columns
                    if col != working_gdf.geometry.name
                },
            }
            yield json.dumps(feature, separators=(",", ":")) + "\n"

    headers = {"Content-Type": "application/geo+json-seq"}
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}.geojsonl"'

    return (
        StreamingResponse(
            generate_features(), media_type="application/geo+json-seq", headers=headers
        ),
        {},
    )


def _format_csv(
    gdf: gpd.GeoDataFrame, filename: Optional[str] = None
) -> Tuple[str, Dict[str, str]]:
    """Format as CSV with WKT geometry column."""
    # Convert geometry to WKT
    gdf_copy = gdf.copy()
    gdf_copy["geometry"] = gdf_copy.geometry.to_wkt()

    # Convert to CSV
    csv_data = gdf_copy.to_csv(index=False)

    headers = {"Content-Type": "text/csv"}
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}.csv"'

    return csv_data, headers


def _format_parquet(
    gdf: gpd.GeoDataFrame, filename: Optional[str] = None
) -> Tuple[bytes, Dict[str, str]]:
    """Return GeoParquet file as bytes."""
    import io

    buffer = io.BytesIO()
    gdf.to_parquet(buffer)
    data = buffer.getvalue()

    headers = {"Content-Type": "application/vnd.apache.parquet"}
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}.parquet"'

    return data, headers


def parse_bbox(bbox_str: str) -> Tuple[float, float, float, float]:
    """Parse bbox string into coordinates.

    Args:
        bbox_str: Comma-separated coordinates "west,south,east,north"

    Returns:
        Tuple of (west, south, east, north)
    """
    try:
        coords = [float(x.strip()) for x in bbox_str.split(",")]
        if len(coords) != 4:
            raise ValueError("bbox must have exactly 4 coordinates")
        west, south, east, north = coords

        # Basic validation
        if west >= east or south >= north:
            raise ValueError("Invalid bbox: west >= east or south >= north")
        if west < -180 or east > 180 or south < -90 or north > 90:
            raise ValueError("Coordinates out of valid range")

        return west, south, east, north
    except (ValueError, TypeError) as e:
        raise ValueError(f"Invalid bbox format: {bbox_str}") from e
