"""Shared map-read semantics; engine-specific selection stays in adapters."""

import json
from collections.abc import Mapping, Sequence
from typing import Any

import shapely

from ghsci.spatial.geo import reproject, reproject_many
from ghsci.storage.interfaces.feature import FeatureGeoJSONRow, FeatureRow


def drawable_properties(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """A feature's attributes as GeoJSON properties: a geometry kept as an attribute
    (``*_wkb_hex``, e.g. an open space's public part) is not one to draw or export."""
    return {k: v for k, v in attributes.items() if not k.endswith("_wkb_hex")}


def geojson_geometries(geometries: Any, *, src_crs: str) -> list[dict[str, Any]]:
    """Preserve the scenario path's full coordinate precision and XY transform."""
    projected = reproject_many(geometries, src_crs=src_crs, dst_crs="EPSG:4326")
    return [json.loads(json.dumps(shapely.geometry.mapping(g))) for g in projected]


def scenario_geojson(
    rows: Sequence[FeatureRow],
    *,
    src_crs: str,
    bbox: tuple[float, float, float, float] | None,
    limit: int | None,
) -> list[FeatureGeoJSONRow]:
    """Filter effective rows before limiting; emit WGS84 JSON containers.

    Filter in the stored CRS, matching the indexed baseline predicate. No
    connection or lazy native result escapes this function.
    """
    if limit == 0 or not rows:
        return []
    geometries = shapely.from_wkb([bytes.fromhex(r.geometry_wkb_hex) for r in rows])
    if bbox is not None:
        envelope = reproject(shapely.box(*bbox), src_crs="EPSG:4326", dst_crs=src_crs)
        selected = shapely.intersects(geometries, envelope)
        rows = [r for r, keep in zip(rows, selected, strict=True) if keep]
        geometries = geometries[selected]
    if limit is not None:
        rows = rows[:limit]
        geometries = geometries[:limit]
    converted = geojson_geometries(geometries, src_crs=src_crs)
    return [
        FeatureGeoJSONRow(
            id=r.id,
            type_slug=r.type_slug,
            name=r.name,
            geometry=g,
            properties=drawable_properties(r.attributes_json),
        )
        for r, g in zip(rows, converted, strict=True)
    ]
