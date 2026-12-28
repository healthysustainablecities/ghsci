"""The custom-areas preview: a file of areas over the draft region, before a run.

Reuses, rather than copies, what the run and the region preview use: the region
comes from ``preview_region`` (one region-resolution path, its own cache), the file
is staged by ``staged_vector_upload``, read and checked by ``check_area_file`` (the
loader's own reader), and the result is memoized by ``cached_preview``.

What it returns is bounded for display: the shapes are simplified for the map and
the skipped rows listed only in part (``SKIPPED_ROWS_LISTED``). Neither touches what
``check_area_file`` reads, so the run, which stores the areas, is unaffected.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

import shapely
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import canonical_digest
from ghsci.api.class_counts import unprocessable
from ghsci.api.errors import RegionResolutionError
from ghsci.api.region_service import (
    RegionPreviewRequest,
    geometry_geojson,
    preview_region,
)
from ghsci.api.upload_staging import cached_preview, staged_vector_upload
from ghsci.geocoding import GeocodingService
from ghsci.loaders.builtins._custom_area_file import (
    AREA_FILE_RULES_VERSION,
    CheckedAreas,
    SkipReason,
    check_area_file,
)
from ghsci.roi._geometry import geometry_from_geojson
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.project_config import CRSReference, crs_id, source_crs_for
from ghsci.settings.region import RegionDefinition


class CustomAreasPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: RegionDefinition
    """The draft region the areas are clipped to (the Settings page's, so the
    preview works before the project is saved)."""
    default_source_crs: CRSReference | None = None
    metric_crs: CRSReference | None = None
    """Measures the overlap widths, as the run does; ``None`` auto-picks UTM."""
    areas: CustomAreasConfig
    """The file and how to read it, as the project saves it. The preview reads
    ``path``, ``name_column``, ``layer``, ``where`` and ``source_crs``; the
    rest (``report_by_areas``, ``original_filename``) does not change what is drawn."""


SKIPPED_ROWS_LISTED = 20
"""The skipped rows listed per reason; ``skipped_counts`` counts them all."""

DISPLAY_TOLERANCE_SHARE = 1 / 2000
"""The display simplification's tolerance, as a share of the bbox diagonal: about
under a pixel on a map that fits the bbox."""

PREVIEW_SHAPE_VERSION = 3
"""Bump when the cached preview's shape changes through this service's own display
shaping: ``DISPLAY_TOLERANCE_SHARE``, ``SKIPPED_ROWS_LISTED`` or
``_preview_from_checked``. It joins ``AREA_FILE_RULES_VERSION`` in the cache key."""


class SkippedArea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row: int
    """0-based row in the file."""
    reason: SkipReason


class CustomAreasPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    areas: dict[str, Any]
    """GeoJSON FeatureCollection of the areas clipped to the region; properties
    ``row``, ``name``, ``analysed_share`` and ``overlaps``. The shapes are simplified
    for display (``DISPLAY_TOLERANCE_SHARE``); the figures are the file's own."""
    outside: dict[str, Any]
    """GeoJSON FeatureCollection of the parts of areas outside the region, and of
    the rows wholly outside it (the first ``SKIPPED_ROWS_LISTED``); property ``row``.
    Simplified for display, as ``areas``."""
    columns: list[str]
    """The file's attribute columns, for the name-column choice."""
    skipped: list[SkippedArea]
    """The first ``SKIPPED_ROWS_LISTED`` skipped rows of each reason, in file order."""
    skipped_counts: dict[SkipReason, int]
    """How many rows were skipped, by reason (only the reasons that occur)."""
    file_overlaps: bool
    region: dict[str, Any]
    """The region's (unbuffered) GeoJSON geometry. Simplified for display, as
    ``areas``."""
    bbox: tuple[float, float, float, float]
    """Bounds of the areas, as uploaded, the rows wholly outside the region that
    ``outside`` draws, and the region together."""


def _preview_from_checked(checked: CheckedAreas, region: Any) -> CustomAreasPreview:
    drawn_outside = [r for r in checked.skipped if r.reason == "outside_region"][
        :SKIPPED_ROWS_LISTED
    ]
    x0, y0, x1, y1 = (
        float(b)
        for b in shapely.total_bounds(
            [
                region,
                *(k.whole for k in checked.areas),
                *(s.whole for s in drawn_outside),
            ]
        )
    )
    tolerance = math.hypot(x1 - x0, y1 - y0) * DISPLAY_TOLERANCE_SHARE

    def drawn(geometry: Any, properties: dict[str, Any]) -> dict[str, Any]:
        # display only
        return {
            "type": "Feature",
            "geometry": geometry_geojson(geometry, tolerance),
            "properties": properties,
        }

    outside = []
    for kept in checked.areas:
        if kept.analysed_share >= 1:
            continue  # wholly inside
        # display only: what the clip cut off
        part = shapely.difference(kept.whole, kept.clipped)
        if not part.is_empty and part.area > 0:
            outside.append(drawn(part, {"row": kept.row}))
    for s in drawn_outside:
        outside.append(drawn(s.whole, {"row": s.row}))
    counts = Counter(s.reason for s in checked.skipped)
    listed: Counter[SkipReason] = Counter()
    skipped = []
    for s in checked.skipped:
        listed[s.reason] += 1
        if listed[s.reason] <= SKIPPED_ROWS_LISTED:
            skipped.append(SkippedArea(row=s.row, reason=s.reason))
    return CustomAreasPreview(
        areas={
            "type": "FeatureCollection",
            "features": [
                drawn(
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
        skipped=skipped,
        skipped_counts=dict(counts),
        file_overlaps=checked.file_overlaps,
        # the clip above used the full geometry; the client gets a display copy
        region=geometry_geojson(region, tolerance),
        bbox=(x0, y0, x1, y1),
    )


def _compute_preview(
    local_path: str,
    region_geojson: dict[str, Any],
    areas: CustomAreasConfig,
    source_crs: str,
    metric_crs: str | None,
) -> CustomAreasPreview:
    """The preview on a cache miss: the region is parsed only here."""
    region = geometry_from_geojson(region_geojson)
    return _preview_from_checked(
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
    as for the region preview; no file at all is a 422."""
    areas = request.areas
    if not areas.path:
        raise unprocessable("areas.path is not set: choose a file of areas first")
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
    if region_geojson is None:  # include_geometry=True asked for it
        raise RegionResolutionError("The region preview returned no geometry.")
    source_crs = source_crs_for(areas.source_crs, request.default_source_crs)
    metric_crs = crs_id(request.metric_crs)
    try:
        # as its run: the file kind is checked, staged or not, before any read
        with staged_vector_upload(
            areas.path,
            deployment=deployment,
            owner_id=owner_id,
            field_label="custom_areas.path",
            single_file="always",
        ) as (local_path, content_sha256):
            # The fields the preview reads only: not ``report_by_areas``.
            identity = {
                "region": canonical_digest(region_geojson),  # the clip's geometry
                "file_content_sha256": content_sha256,
                "name_column": areas.name_column,
                "layer": areas.layer,
                "where": areas.where,
                "source_crs": source_crs,
                "metric_crs": metric_crs,
            }
            return cached_preview(
                "custom_area_preview",
                f"custom_area_preview:v{AREA_FILE_RULES_VERSION}.{PREVIEW_SHAPE_VERSION}:"
                f"{canonical_digest(identity)}",
                CustomAreasPreview,
                lambda: _compute_preview(
                    local_path, region_geojson, areas, source_crs, metric_crs
                ),
                deployment=deployment,
            )
    except (ValueError, OSError, RuntimeError) as exc:
        # RuntimeError: a pyogrio or pyproj error past the ones ``check_area_file``
        # words, as ``preview_region`` catches them.
        raise RegionResolutionError(str(exc)) from exc


__all__ = [
    "CustomAreasPreview",
    "CustomAreasPreviewRequest",
    "SkippedArea",
    "preview_custom_areas",
]
