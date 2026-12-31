"""Stored layer CRS, resolved on the caller's connection/snapshot."""

import re
from typing import Any

from ghsci.storage._crs_agreement import first_sample_point, require_engine_agreement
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


def require_readable_sample_points(
    conn: Any, project_id: ProjectId, batch: Any
) -> None:
    """Refuse a batch whose sample points PostGIS would read back somewhere else."""
    from psycopg.errors import InternalError_

    xy = first_sample_point(batch)
    if xy is None:
        return
    crs = layer_geometry_crs(conn, project_id, "sample_point")
    if crs == "EPSG:4326":  # a project with no network: nothing is converted
        return
    try:
        lonlat = conn.execute(
            "SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_Transform("
            "ST_SetSRID(ST_MakePoint(%s, %s), %s::int), 4326) AS p) AS t",
            (*xy, crs_srid(crs)),
        ).fetchone()
    except InternalError_:  # "Cannot find SRID (n) in spatial_ref_sys"
        lonlat = None
    require_engine_agreement(crs, xy, lonlat)
