"""The custom-areas preview: a file of areas over the draft region, before a run.

Reuses, rather than copies, what the run and the region preview use: the region
comes from ``preview_region`` (one region-resolution path, its own cache), the file
is staged by ``staged_vector_upload``, read and checked by ``check_area_file`` (the
loader's own reader), and the result is memoized by ``cached_preview``.
"""

from __future__ import annotations

from typing import Any, Literal

import shapely
import shapely.geometry
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import canonical_digest
from ghsci.api.errors import RegionResolutionError
from ghsci.api.region_service import RegionPreviewRequest, preview_region
from ghsci.api.upload_staging import cached_preview, staged_vector_upload
from ghsci.geocoding import GeocodingService
from ghsci.loaders.builtins._custom_area_file import CheckedAreas, check_area_file
from ghsci.roi._geometry import geometry_from_geojson
from ghsci.settings.project_config import CRSReference
from ghsci.settings.region import RegionDefinition


class CustomAreasFile(BaseModel):
    """The file of areas and how to read it (the ``custom_areas`` file options)."""

    model_config = ConfigDict(extra="forbid")

    path: str
    name_column: str | None = None
    layer: str | None = None
    where: str | None = None
    source_crs: str | None = None
    """The coordinate system of a file that states none; ``None`` falls back to
    the project's ``default_source_crs``, then EPSG:4326."""


class CustomAreasPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: RegionDefinition
    """The draft region the areas are clipped to (the Settings page's, so the
    preview works before the project is saved)."""
    default_source_crs: CRSReference | None = None
    metric_crs: CRSReference | None = None
    """Measures the overlap widths, as the run does; ``None`` auto-picks UTM."""
    areas: CustomAreasFile


class SkippedArea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row: int
    """0-based row in the file."""
    reason: Literal["no_polygon", "outside_region"]


class CustomAreasPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    areas: dict[str, Any]
    """GeoJSON FeatureCollection of the areas clipped to the region; properties
    ``row``, ``name``, ``analysed_share`` and ``overlaps``."""
    outside: dict[str, Any]
    """GeoJSON FeatureCollection of the parts of areas outside the region;
    property ``row``."""
    columns: list[str]
    """The file's attribute columns, for the name-column choice."""
    skipped: list[SkippedArea]
    file_overlaps: bool
    region: dict[str, Any]
    """The region's (unbuffered) GeoJSON geometry."""
    bbox: tuple[float, float, float, float]
    """Bounds of the areas, as uploaded, and the region together."""


def _feature(geometry: Any, properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": shapely.geometry.mapping(geometry),
        "properties": properties,
    }


def _preview_from_checked(
    checked: CheckedAreas, region: Any, region_geojson: dict[str, Any]
) -> CustomAreasPreview:
    outside = []
    for kept in checked.areas:
        part = kept.whole.difference(region)
        if not part.is_empty and part.area > 0:
            outside.append(_feature(part, {"row": kept.row}))
    x0, y0, x1, y1 = (
        float(b)
        for b in shapely.total_bounds([region, *(k.whole for k in checked.areas)])
    )
    return CustomAreasPreview(
        areas={
            "type": "FeatureCollection",
            "features": [
                _feature(
                    kept.clipped,
                    {
                        "row": kept.row,
                        "name": kept.name,
                        "analysed_share": kept.analysed_share,
                        "overlaps": index in checked.overlapping,
                    },
                )
                for index, kept in enumerate(checked.areas)
            ],
        },
        outside={"type": "FeatureCollection", "features": outside},
        columns=checked.columns,
        skipped=[SkippedArea(row=s.row, reason=s.reason) for s in checked.skipped],
        file_overlaps=checked.file_overlaps,
        region=region_geojson,
        bbox=(x0, y0, x1, y1),
    )


def preview_custom_areas(
    request: CustomAreasPreviewRequest,
    *,
    geocoder: GeocodingService | None,
    deployment: Any | None,
    owner_id: str | None,
) -> CustomAreasPreview:
    """The areas of ``request.areas`` over ``request.region``, as the run reads them.

    A file that cannot be read or checked is a ``RegionResolutionError`` (400),
    as for the region preview."""
    summary = preview_region(
        RegionPreviewRequest(
            region=request.region,
            default_source_crs=request.default_source_crs,
            include_geometry=True,
        ),
        geocoder=geocoder,
        deployment=deployment,
        owner_id=owner_id,
    )
    region_geojson = summary.geometry_geojson
    assert region_geojson is not None  # include_geometry=True
    areas = request.areas
    source_crs = (
        areas.source_crs
        or (
            request.default_source_crs.id
            if request.default_source_crs is not None
            else None
        )
        or "EPSG:4326"
    )
    metric_crs = request.metric_crs.id if request.metric_crs is not None else None
    try:
        region = geometry_from_geojson(region_geojson)
        with staged_vector_upload(
            areas.path,
            deployment=deployment,
            owner_id=owner_id,
            field_label="custom_areas.path",
        ) as (local_path, content_sha256):
            identity = {
                "region": summary.preview_hash,
                "file_content_sha256": content_sha256,
                "name_column": areas.name_column,
                "layer": areas.layer,
                "where": areas.where,
                "source_crs": source_crs,
                "metric_crs": metric_crs,
            }
            return cached_preview(
                "custom_area_preview",
                f"custom_area_preview:v1:{canonical_digest(identity)}",
                CustomAreasPreview,
                lambda: _preview_from_checked(
                    check_area_file(
                        local_path,
                        region=region,
                        name_column=areas.name_column,
                        layer=areas.layer,
                        where=areas.where,
                        source_crs=source_crs,
                        metric_crs=metric_crs,
                    ),
                    region,
                    region_geojson,
                ),
                deployment=deployment,
            )
    except (ValueError, OSError, RuntimeError) as exc:
        # RuntimeError: pyogrio's DataSourceError for a file it cannot open, as
        # ``preview_region`` catches it.
        raise RegionResolutionError(str(exc)) from exc


__all__ = [
    "CustomAreasFile",
    "CustomAreasPreview",
    "CustomAreasPreviewRequest",
    "SkippedArea",
    "preview_custom_areas",
]
