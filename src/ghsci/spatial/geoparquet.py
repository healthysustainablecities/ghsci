"""GeoParquet file metadata, shared by both storage adapters.

A parquet file is only *Geo*Parquet because of one file-level key-value pair
named ``geo``. Both export paths write it themselves rather than leaning on a
writer's own behaviour — DuckDB's ``COPY`` takes it via ``KV_METADATA`` and the
Postgres path attaches it to the Arrow schema — so the two engines emit the
same declaration and neither depends on a library's format defaults surviving a
version bump.

The declaration is deliberately minimal:

* ``encoding`` is WKB, the only encoding required by the spec and the one both
  writers already produce (``ST_AsBinary``/``ST_Transform`` on one side,
  DuckDB's native parquet geometry on the other).
* ``geometry_types`` is empty, which the spec defines as "no assertion". The
  honest alternative would be to read each layer's ``geometry_family`` and
  translate it, but that is a query per export to state something no reader
  needs — and a wrong assertion is worse than none.
* ``crs`` is omitted, which the spec defines as OGC:CRS84 — longitude/latitude
  in that order, which is exactly what both exports produce for EPSG:4326.
"""

from __future__ import annotations

import json

#: The spec version whose semantics this metadata is written against.
GEOPARQUET_VERSION = "1.1.0"

#: Name of the geometry column both exports write.
GEOMETRY_COLUMN = "geometry"

#: Rows per parquet row group. DuckDB's own default, set explicitly on both
#: writers so the two engines' files scan alike.
PARQUET_ROW_GROUP_SIZE = 122880


def geo_metadata_json(column: str = GEOMETRY_COLUMN) -> str:
    """The ``geo`` file-metadata value, as the JSON string both writers store."""
    return json.dumps(
        {
            "version": GEOPARQUET_VERSION,
            "primary_column": column,
            "columns": {column: {"encoding": "WKB", "geometry_types": []}},
        }
    )


__all__ = [
    "GEOMETRY_COLUMN",
    "GEOPARQUET_VERSION",
    "PARQUET_ROW_GROUP_SIZE",
    "geo_metadata_json",
]
