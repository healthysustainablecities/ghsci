"""Shared map-read semantics; engine-specific selection stays in adapters."""

import json
from collections.abc import Mapping, Sequence
from typing import Any

import shapely

from ghsci.spatial.geo import reproject, reproject_many
from ghsci.storage.ids import ScenarioId
from ghsci.storage.interfaces.feature import FeatureGeoJSONRow, FeatureRow
from ghsci.storage.interfaces.observation import ObservationRepository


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


def enrich_geojson(
    rows: list[FeatureGeoJSONRow],
    *,
    observations: ObservationRepository,
    feature_type_slug: str,
    scenario_id: ScenarioId | None,
    attribute_keys: list[str] | None,
) -> list[FeatureGeoJSONRow]:
    """Resolve only this page's observations using the canonical overlay rules.

    One bounded query per requested attribute, never one query per feature.
    Filters apply before overlay/pagination, including scenario-added features.
    """
    if not rows or not attribute_keys:
        return rows
    by_id = {r.id: dict(r.properties) for r in rows}
    for key in dict.fromkeys(attribute_keys):
        for obs in observations.list_current_observations(
            attribute_key=key,
            feature_type_slug=feature_type_slug,
            scenario_id=scenario_id,
            feature_ids=by_id.keys(),
        ):
            if obs.quality_flag != "null" and obs.value_numeric is not None:
                by_id[obs.feature_id][key] = float(obs.value_numeric)
    return [r.model_copy(update={"properties": by_id[r.id]}) for r in rows]
