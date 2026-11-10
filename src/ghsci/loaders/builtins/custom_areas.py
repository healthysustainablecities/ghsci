"""``CustomAreasLoader`` — the user's polygons, reported as a grain (ADR 0020).

Reads one uploaded vector file and writes each polygon as a ``custom_area`` feature,
clipped to the analysis region: an area's figures describe the part that was analysed,
so its stored geometry is that part too, and the map colours nothing else.

Each area carries its grid cells' shares (ADR 0021): of each cell's area and of its
people, measured by the call that measures the region's (``boundary_shares``), on the
same stored cell footprints and the same population raster. So areas that tile the region
add up, cell by cell, to the region's own shares.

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
from ghsci.loaders.builtins._custom_area_shares import (
    CELL_AREA_SHARES_ATTRIBUTE,
    CELL_PEOPLE_SHARES_ATTRIBUTE,
    FILE_OVERLAPS_ATTRIBUTE,
)
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins.raster_grid import RasterGridLoader, RasterGridLoaderParams
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
)
from ghsci.roi._geometry import (
    coerce_to_polygonal,
    planar_area_km2,
    resolve_metric_crs,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

ANALYSED_SHARE_ATTRIBUTE = "analysed_share"
"""The share of an area, as uploaded, that lies inside the analysis region."""

OVERLAP_MIN_WIDTH_M = 10.0
"""The mean width, in metres, above which two areas overlap (``FILE_OVERLAPS_ATTRIBUTE``):
thicker than the offsets of neighbours digitised along a shared edge."""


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

    population: dict[str, Any]
    """The ``raster_grid`` role's params, as the resolver gives them: the raster the
    people shares are read from, read as the grid reads it."""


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


def _file_overlaps(shapes: list[Any], region: Any, metric_crs: str | None) -> bool:
    """Whether some pair of ``shapes`` overlaps (``FILE_OVERLAPS_ATTRIBUTE``): the
    polygonal part of their intersection, projected to the metric CRS, has an area and
    a mean width ``2 × area ÷ perimeter`` (holes included) above ``OVERLAP_MIN_WIDTH_M``.
    The lines and points where a pair touches are left out, of the perimeter too."""
    from ghsci.spatial.geo import reproject

    tree = shapely.STRtree(shapes)
    crs: str | None = None
    for i, j in zip(*tree.query(shapes, predicate="intersects"), strict=True):
        if i >= j:
            continue
        parts = shapely.get_parts(shapely.intersection(shapes[i], shapes[j]))
        polygons = shapely.get_parts(
            [p for p in parts if p.geom_type in ("Polygon", "MultiPolygon")]
        )
        if not len(polygons):
            continue
        crs = crs or resolve_metric_crs(region, metric_crs)
        polygonal = reproject(
            shapely.MultiPolygon(list(polygons)), src_crs="EPSG:4326", dst_crs=crs
        )
        area = polygonal.area
        if area > 0 and 2 * area / shapely.length(polygonal) > OVERLAP_MIN_WIDTH_M:
            return True
    return False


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


def _cell_shares(
    population: dict[str, Any],
    grid_result: LoaderRunResult,
    areas: list[Any],
) -> list[tuple[dict[str, float], dict[str, float]]]:
    """Each area's ``(area shares, people shares)`` of the grid's cells, ``{str(cell
    id): share}`` with share > 0, keys sorted.

    Measured as the grid measured each cell's region share: the stored EPSG:4326 cell
    footprints (the ones the grid's fractions were taken on), the cell's
    ``population_total``, and the raster opened once. Cells that are source pixels
    (``population_share_basis == "area"``) take the area share for people too."""
    import rasterio

    from ghsci.loaders.builtins._grid_allocation import boundary_shares
    from ghsci.loaders.builtins._raster_preflight import validate_raster_source

    params = RasterGridLoaderParams.model_validate(population)
    cells = [
        feature
        for feature in grid_result.applied.get("features", [])
        if feature.type_slug == "grid_cell"
    ]
    people: dict[Any, float] = {
        obs.feature_id: float(obs.value_numeric)
        for obs in grid_result.applied.get("observations", [])
        if obs.attribute_key == "population_total" and obs.value_numeric is not None
    }
    bases = {
        (cell.attributes_json or {}).get("population_share_basis", "pixels")
        for cell in cells
    }
    if len(bases) > 1:
        raise RuntimeError(
            "The grid's cells disagree on how their people were "
            f"shared with the region ({sorted(bases)}), so the areas cannot be "
            "measured the same way."
        )
    cells_are_pixels = bases == {"area"}
    footprints = [_upstreams.decode_wkb_hex(cell.geometry_wkb_hex) for cell in cells]
    tree = shapely.STRtree(footprints)

    out: list[tuple[dict[str, float], dict[str, float]]] = []
    with rasterio.open(params.source_path) as src:
        source_profile = validate_raster_source(
            src, band=params.band, source_path=str(params.source_path)
        )
        for area in areas:
            # Only the cells the area reaches: every other share is 0.
            near = sorted(int(i) for i in tree.query(area, predicate="intersects"))
            area_shares, people_shares = boundary_shares(
                [footprints[i] for i in near],
                [people.get(cells[i].id, 0.0) for i in near],
                area,
                src=src,
                params=params,
                source_profile=source_profile,
                cells_are_pixels=cells_are_pixels,
            )
            keys = [str(cells[i].id) for i in near]
            out.append(
                (
                    _positive(keys, area_shares),
                    _positive(keys, people_shares),
                )
            )
    return out


def _positive(keys: list[str], shares: list[float]) -> dict[str, float]:
    return {
        key: float(share)
        for key, share in sorted(zip(keys, shares, strict=True))
        if share > 0.0
    }


@source_loader(
    provider="derived",
    integration_role="custom_areas",
    upstream_loaders=["region", "raster_grid"],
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
                ),
                # The raster the people shares are read from.
                "population": RasterGridLoader.source_fingerprint(params["population"]),
            }
        )

    @staticmethod
    def key_params(params: dict[str, Any]) -> dict[str, Any]:
        """What of ``params`` the reuse key reads (``KeyParamsHook``): the population
        params as the grid's own key reads them, without the staged or cached path
        the raster was read from. Its bytes are in ``source_fingerprint``."""
        from ghsci.loaders._ingestion import params_for_key

        return {
            **params,
            "population": params_for_key(RasterGridLoader, params["population"]),
        }

    @staticmethod
    def resolve_runtime_params(
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """The population params resolved as the grid resolves them: a fetched
        raster is the one the grid downloaded, read back from the fetch cache.

        ``force_refresh`` is not passed on: the grid ran first in this apply and
        already refreshed the cache, and a second download could differ from the
        raster the grid's cells were made from."""
        del force_refresh
        return {
            **params,
            "population": RasterGridLoader.resolve_runtime_params(
                dict(params["population"]), upstreams, force_refresh=False
            ),
        }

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

        overlaps = _file_overlaps(
            [clipped for _, _, clipped, _ in kept], region, params.metric_crs
        )

        cell_shares = _cell_shares(
            params.population, upstreams["raster_grid"], [k[2] for k in kept]
        )

        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))
        features = []
        for (row, name, clipped, share), shares in zip(kept, cell_shares, strict=True):
            attributes: dict[str, Any] = {
                "crs": "EPSG:4326",
                ANALYSED_SHARE_ATTRIBUTE: min(1.0, share),
                FILE_OVERLAPS_ATTRIBUTE: overlaps,
            }
            if params.planar_area:
                attributes["planar_area_km2"], attributes["planar_area_crs"] = (
                    planar_area_km2(clipped, params.metric_crs)
                )
            (
                attributes[CELL_AREA_SHARES_ATTRIBUTE],
                attributes[CELL_PEOPLE_SHARES_ATTRIBUTE],
            ) = shares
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
    "CELL_AREA_SHARES_ATTRIBUTE",
    "CELL_PEOPLE_SHARES_ATTRIBUTE",
    "FILE_OVERLAPS_ATTRIBUTE",
    "OVERLAP_MIN_WIDTH_M",
    "CustomAreasExpectations",
    "CustomAreasLoader",
    "CustomAreasLoaderParams",
]
