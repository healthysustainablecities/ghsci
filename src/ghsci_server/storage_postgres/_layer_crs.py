"""Stored layer CRS, resolved on the caller's connection/snapshot."""

import re
from typing import Any

from ghsci.storage.ids import ProjectId


def layer_geometry_crs(conn: Any, project_id: ProjectId, type_slug: str) -> str:
    """Only sample_point inherits the network sentinel's metric CRS."""
    if type_slug != "sample_point":
        return "EPSG:4326"
    row = conn.execute(
        "SELECT attributes_json FROM feature WHERE project_id = %s "
        "AND is_current AND type_slug = 'network' LIMIT 1",
        (project_id,),
    ).fetchone()
    return str((row[0] or {}).get("target_crs") or "EPSG:4326") if row else "EPSG:4326"


def crs_srid(crs: str) -> int:
    """An EPSG authority string as a PostGIS SRID; reject unsupported forms."""
    match = re.fullmatch(r"EPSG:(\d+)", crs.strip(), flags=re.IGNORECASE)
    if match is None:
        raise ValueError(f"unsupported CRS for tiling: {crs!r}")
    return int(match.group(1))
