"""``CustomAreasLoader`` — the user's polygons, reported as a grain (ADR 0020).

Reads one uploaded vector file and writes each polygon as a ``custom_area`` feature,
clipped to the analysis region: an area's figures describe the part that was analysed,
so its stored geometry is that part too, and the map colours nothing else.

No relationship rows. A grid cell can sit in several areas and containment is one parent
per child, so an edge would retire the cell's edge to its region; an area's edge to the
region would reach the region's scenario rollups as a cell without people. The indicators
work the cells and sample points of an area out from geometry when they run
(``indicators/builtins/custom_areas.py``).

ponytail: clipped here once, so a scenario that replaced the region would keep areas
clipped to the old one. Scenario runs are refused today (``CreateWorkflowRequest``);
clip in the kernels when they open.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import shapely
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import canonical_digest
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
)
from ghsci.roi._geometry import coerce_to_polygonal, planar_area_km2
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

FILE_OVERLAPS_ATTRIBUTE = "file_overlaps"
"""On every area of a file whose polygons overlap: their colours would stack, so the
map draws outlines."""

ANALYSED_SHARE_ATTRIBUTE = "analysed_share"
"""The share of an area, as uploaded, that lies inside the analysis region."""

# Boundary files rarely share edges exactly: slivers this small are not overlaps.
_OVERLAP_TOLERANCE = 1e-3


class CustomAreasLoaderParams(BaseModel):
    """Validated input for ``CustomAreasLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str
    """The staged polygon file."""

    name_column: str | None = None
    """Column holding each area's name; ``None`` numbers them in file order."""

    feature_type_id: str
    """The pre-registered ``feature_type.id`` for ``custom_area``."""

    region_record_ref: str = REGION_SOURCE_RECORD_REF
    """The unbuffered region the areas are clipped to."""

    planar_area: bool = False
    """Stamp each area with its area in the metric CRS, as ``RegionLoader`` stamps the
    region. The resolver sets this under a methodology whose ``region_area`` is
    ``"planar"``."""

    metric_crs: str | None = None
    """The CRS of ``planar_area``; ``None`` is an auto-picked UTM zone."""


class CustomAreasExpectations(ExpectationSet):
    """``derive`` writes at least one area or raises."""

    expected_min_features: int = 1


def _polygonal(geom: Any) -> Any | None:
    """``geom`` made valid and reduced to its polygons; ``None`` if it has none."""
    if geom is None or geom.is_empty:
        return None
    try:
        return coerce_to_polygonal(shapely.make_valid(geom), context="custom area")
    except ValueError:
        return None


def _read_areas(path: str, name_column: str | None) -> list[tuple[str, Any]]:
    """Every row of the file as ``(name, geometry)`` in EPSG:4326, in file order."""
    import geopandas as gpd
    import pandas as pd

    layers = gpd.list_layers(path)["name"].tolist()
    if len(layers) != 1:
        raise ValueError(
            f"CustomAreasLoader: the file has {len(layers)} layers "
            f"({', '.join(layers)}), so which one to read is not known. Upload a file "
            "with one layer."
        )
    frame = gpd.read_file(path)
    if frame.crs is None:
        raise ValueError(
            "CustomAreasLoader: the file does not say which coordinate system it is "
            "in. Upload a file that does."
        )
    columns = [str(column) for column in frame.columns if column != "geometry"]
    if name_column is not None and name_column not in columns:
        raise ValueError(
            f"CustomAreasLoader: the file has no column {name_column!r}. It has: "
            f"{', '.join(columns)}."
        )
    frame = frame.to_crs("EPSG:4326")
    names = frame[name_column] if name_column is not None else [None] * len(frame)
    return [
        (f"Area {row + 1}" if pd.isna(name) else str(name), geometry)
        for row, (name, geometry) in enumerate(zip(names, frame.geometry, strict=True))
    ]


@source_loader(
    provider="derived",
    integration_role="custom_areas",
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["custom_area"],
    parameters=CustomAreasLoaderParams,
    expectation_set=CustomAreasExpectations,
)
class CustomAreasLoader:
    """One ``custom_area`` feature per polygon of the file, clipped to the region."""

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """The file's bytes: ``source_path`` is a fresh staged copy on every run and
        is out of the reuse key, so a replaced file would otherwise reuse the old
        ingestion run."""
        from ghsci.loaders._fingerprint import sha256_files

        return canonical_digest(
            {
                "file_sha256": sha256_files(
                    [params["source_path"]],
                    error_prefix="CustomAreasLoader.source_fingerprint",
                )
            }
        )

    @classmethod
    def external_file_reports(cls, params: dict[str, Any]) -> list[ExternalFileReport]:
        path = Path(params["source_path"])
        return [
            ExternalFileReport(
                path=path, format=path.suffix.lstrip(".").lower() or "vector"
            )
        ]

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = CustomAreasLoaderParams.model_validate(ctx.params)
        region_result: LoaderRunResult = upstreams["region"]
        region = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="CustomAreasLoader"
        )

        rows = _read_areas(params.source_path, params.name_column)
        whole = [(name, _polygonal(geometry)) for name, geometry in rows]
        polygons = sum(shape is not None for _, shape in whole)
        if not polygons:
            raise ValueError(
                "CustomAreasLoader: the file has no polygons. Upload a file of areas, "
                "not points or lines."
            )

        kept: list[tuple[int, str, Any, float]] = []
        for row, (name, shape) in enumerate(whole):
            if shape is None:
                continue
            clipped = _polygonal(shapely.intersection(shape, region))
            if clipped is not None:
                kept.append((row, name, clipped, clipped.area / shape.area))
        if not kept:
            raise ValueError(
                "CustomAreasLoader: no area touches the study region. Check that the "
                "file covers this city and states its coordinate system correctly."
            )

        shapes = [clipped for _, _, clipped, _ in kept]
        total = sum(shape.area for shape in shapes)
        overlaps = bool(
            total - shapely.union_all(shapes).area > _OVERLAP_TOLERANCE * total
        )

        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))
        features = []
        for row, name, clipped, share in kept:
            attributes: dict[str, Any] = {
                "crs": "EPSG:4326",
                ANALYSED_SHARE_ATTRIBUTE: min(1.0, share),
                FILE_OVERLAPS_ATTRIBUTE: overlaps,
            }
            if params.planar_area:
                attributes["planar_area_km2"], attributes["planar_area_crs"] = (
                    planar_area_km2(clipped, params.metric_crs)
                )
            features.append(
                FeatureWrite(
                    feature_type_id=feature_type_id,
                    type_slug="custom_area",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=wkb_hex(clipped),
                    name=name,
                    source_record_ref=f"area:{row}",
                    attributes_json=attributes,
                    valid_from=ctx.started_at,
                )
            )
        return CuratedWriteBatch(
            features=features,
            details_json={
                "areas": len(features),
                "skipped_no_polygon": len(whole) - polygons,
                "skipped_outside_region": polygons - len(kept),
                FILE_OVERLAPS_ATTRIBUTE: overlaps,
            },
        )


__all__ = [
    "ANALYSED_SHARE_ATTRIBUTE",
    "FILE_OVERLAPS_ATTRIBUTE",
    "CustomAreasExpectations",
    "CustomAreasLoader",
    "CustomAreasLoaderParams",
]
