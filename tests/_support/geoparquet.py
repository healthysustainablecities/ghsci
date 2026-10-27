"""What a GeoParquet file GHSCI publishes looks like to an outside reader.

pyarrow reads the file's structure, which is what other tools see: the
key-value metadata, each column's Parquet logical type and each chunk's codec.
GDAL then has to open it. pyogrio's GDAL (3.12.4 in the locked wheel) is built
without Arrow, so it has no Parquet driver of its own; it opens GeoParquet
through its ADBC driver, pointed at the DuckDB library already installed with
the ``duckdb`` package. GDAL still reads the ``geo`` metadata itself to find the
geometry column and its CRS.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import shapely

GEOMETRY = "geometry"


def geo_keys(path: Path) -> int:
    """How many ``geo`` key-value pairs the file's footer carries.

    pyarrow's ``metadata`` is a dict, so it keeps one value per key and a
    duplicate is invisible there. The schema's printed form lists every pair
    in the order the footer stores them.
    """
    text = pq.read_schema(path).to_string(
        show_field_metadata=False, show_schema_metadata=True, truncate_metadata=False
    )
    _, _, pairs = text.partition("-- schema metadata --\n")
    return sum(line.startswith("geo: ") for line in pairs.splitlines())


def native_geometry_crs(path: Path, column: str = GEOMETRY) -> Any:
    """The CRS of ``column``'s native Parquet GEOMETRY type, as a pyproj CRS.

    Raises if the column is not annotated GEOMETRY or carries no CRS.
    """
    from pyproj import CRS

    schema = pq.ParquetFile(path).schema
    index = schema.names.index(column)
    logical = json.loads(schema.column(index).logical_type.to_json())
    assert logical["Type"] == "Geometry", logical
    return CRS.from_user_input(logical["crs"])


def codecs(path: Path) -> set[str]:
    """Every column chunk's compression codec, over every row group."""
    meta = pq.ParquetFile(path).metadata
    return {
        meta.row_group(group).column(column).compression
        for group in range(meta.num_row_groups)
        for column in range(meta.num_columns)
    }


def row_group_sizes(path: Path) -> list[int]:
    meta = pq.ParquetFile(path).metadata
    return [meta.row_group(group).num_rows for group in range(meta.num_row_groups)]


def gdal_info(path: Path) -> dict[str, Any]:
    """``pyogrio.read_info`` on the file, through GDAL's ADBC driver."""
    import pyogrio

    spec = importlib.util.find_spec("_duckdb")
    assert spec is not None and spec.origin is not None
    info: dict[str, Any] = pyogrio.read_info(f"ADBC:{path}", ADBC_DRIVER=spec.origin)
    return info


def assert_geoparquet(path: Path, *, rows: int) -> None:
    """One ``geo`` key naming WKB ``geometry``, the native GEOMETRY type in
    OGC:CRS84, zstd throughout, and GDAL opens it with every row."""
    from pyproj import CRS

    assert geo_keys(path) == 1
    geo = json.loads(pq.read_schema(path).metadata[b"geo"])
    assert geo["primary_column"] == GEOMETRY
    assert geo["columns"][GEOMETRY]["encoding"] == "WKB"
    # GEOPARQUET_VERSION 'BOTH': a 1.x key beside the native type.
    assert geo["version"].startswith("1.")
    assert native_geometry_crs(path) == CRS.from_user_input("OGC:CRS84")
    assert codecs(path) == {"ZSTD"}

    info = gdal_info(path)
    assert int(info["features"]) == rows
    assert info["geometry_name"] == GEOMETRY
    assert info["crs"] == "EPSG:4326"


def grid_cell_order(path: Path, *, side: int) -> list[tuple[int, int]]:
    """The ``(column, row)`` of each cell of a ``side`` x ``side`` grid of equal
    cells, in the order the file stores them."""
    table = pq.read_table(path, columns=[GEOMETRY])
    centres = shapely.centroid(shapely.from_wkb(table.column(GEOMETRY).to_pylist()))
    xs, ys = shapely.get_x(centres), shapely.get_y(centres)
    width = (xs.max() - xs.min()) / (side - 1)
    height = (ys.max() - ys.min()) / (side - 1)
    return [
        (round((x - xs.min()) / width), round((y - ys.min()) / height))
        for x, y in zip(xs, ys, strict=True)
    ]


def assert_hilbert_order(cells: list[tuple[int, int]]) -> None:
    """``cells`` walk a 4 x 4 grid the way a Hilbert curve does.

    Every step goes to an edge neighbour, and each run of four fills one
    aligned 2 x 2 block before leaving it. Row-major order breaks the first at
    every row's end, a serpentine scan breaks the second, and a Z-order curve
    breaks the first inside each block. The cells' centres sit at odd eighths
    of the layer's extent, so each lands in its own cell of the curve's second
    level, whatever the curve's orientation.
    """
    assert sorted(cells) == [(i, j) for i in range(4) for j in range(4)]
    for (i1, j1), (i2, j2) in zip(cells, cells[1:], strict=False):
        assert abs(i1 - i2) + abs(j1 - j2) == 1, cells
    for start in range(0, 16, 4):
        assert len({(i // 2, j // 2) for i, j in cells[start : start + 4]}) == 1, cells


__all__ = [
    "GEOMETRY",
    "assert_geoparquet",
    "assert_hilbert_order",
    "codecs",
    "gdal_info",
    "geo_keys",
    "grid_cell_order",
    "native_geometry_crs",
    "row_group_sizes",
]
