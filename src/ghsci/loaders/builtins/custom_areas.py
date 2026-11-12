"""``CustomAreasLoader`` — the user's polygons, reported as a grain (ADR 0020).

Reads one uploaded vector file and writes each polygon as a ``custom_area`` feature,
clipped to the analysis region: an area's figures describe the part that was analysed,
so its stored geometry is that part too, and the map colours nothing else.

Under the GHSCI method (``population_border_cells == "share"``) each area carries its
grid cells' shares (ADR 0021): of each cell's area (geodesic, as the region's) and of its
people, measured on the source pixels by the call that measures the region's
(``pieces_population``), on the same stored cell footprints and the raster the grid read
in this apply. So areas that tile the region add up, cell by cell, to the region's own
shares. Under ``"whole"`` the kernels share cells by planar area and nothing is stored.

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
from typing import Any, Literal
from uuid import UUID

import shapely
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import canonical_digest
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._custom_area_file import (
    ANALYSED_SHARE_ATTRIBUTE,
    FILE_OVERLAPS_ATTRIBUTE,
    OVERLAP_MIN_WIDTH_M,
    check_area_file,
    lower_first,
)
from ghsci.loaders.builtins._custom_area_shares import (
    CELL_AREA_SHARES_ATTRIBUTE,
    CELL_PEOPLE_SHARES_ATTRIBUTE,
)
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._grid_allocation import (
    is_split_with_people,
    pixel_people_fractions,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams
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
    AnalysisRegionOverlap,
    coerce_to_polygonal,
    planar_area_km2,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite


class CustomAreasLoaderParams(BaseModel):
    """Validated input for ``CustomAreasLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str
    """The staged polygon file."""

    name_column: str | None = None
    """Column holding each area's name; ``None`` numbers them in file order."""

    layer: str | None = None
    """The layer to read; ``None`` reads the only one."""

    where: str | None = None
    """A filter on the file's rows (the region file's safe grammar)."""

    source_crs: str = "EPSG:4326"
    """The coordinate system of a file that does not state its own."""

    feature_type_id: str
    """The pre-registered ``feature_type.id`` for ``custom_area``."""

    region_record_ref: str = REGION_SOURCE_RECORD_REF
    """The unbuffered region the areas are clipped to."""

    planar_area: bool = False
    """Stamp each area with its area in the metric CRS, as ``RegionLoader`` stamps the
    region. The resolver sets this under a methodology whose ``region_area`` is
    ``"planar"``."""

    metric_crs: str | None = None
    """The project's metric CRS, which the overlap widths and ``planar_area`` are
    measured in, as the preview measures them; ``None`` is an auto-picked UTM zone."""

    population_border_cells: Literal["share", "whole"]
    """The methodology's ``population_border_cells``: under ``"share"`` each area stores
    its cells' area and people shares; under ``"whole"`` it stores none, since the
    kernels share cells by planar area there."""

    population_sha256: str | None = None
    """The digest of the raster the grid read in this apply, under ``"share"``: set by
    ``resolve_runtime_params`` from the grid's run, so a raster whose bytes changed
    under identical grid rows re-keys the areas. ``None`` under ``"whole"``."""


class CustomAreasExpectations(ExpectationSet):
    """``derive`` writes at least one area or raises."""

    expected_min_features: int = 1


def _cell_shares(
    grid_result: LoaderRunResult, areas: list[Any]
) -> list[tuple[dict[str, float], dict[str, float]]]:
    """Each area's ``(area shares, people shares)`` of the grid's cells, ``{str(cell
    id): share}`` with share > 0, keys sorted.

    Measured as the grid measured each cell's region share: the stored EPSG:4326 cell
    footprints (the ones the grid's fractions were taken on), the geodesic area share,
    and the people share by ``population_shares``' rule, P(cell ∩ area) ÷ P(cell), both
    on the source pixels of the raster the grid read (its resolved ``source_path``).
    Every area's pieces of the cells it splits, plus each distinct split cell's
    footprint once, are measured in one ``pieces_population`` call, and the raster is
    opened only when there are any. The region and the areas thus divide by the same
    pixel people, and areas tiling the region add up to its share. The stored
    ``population_total`` only says whether a cell holds people. A cell that is a source
    pixel (``population_share_basis == "area"``), holds no people (stored, or on its
    pixels), or lies wholly inside the area takes its area share for people too, as
    does every cell when no piece reaches the raster."""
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
    footprints = [_upstreams.decode_wkb_hex(cell.geometry_wkb_hex) for cell in cells]
    tree = shapely.STRtree(footprints)

    near_by_area: list[list[int]] = []
    area_shares_by_area: list[list[float]] = []
    people_shares_by_area: list[list[float]] = []
    # (area, position in its near cells, the cell, the piece inside the area)
    pieces: list[tuple[int, int, int, Any]] = []
    for a, area in enumerate(areas):
        # Only the cells the area reaches: every other share is 0.
        near = sorted(int(i) for i in tree.query(area, predicate="intersects"))
        overlap = AnalysisRegionOverlap(area)
        area_shares, _areas = overlap.evaluate([footprints[i] for i in near])
        for position, i in enumerate(near):
            basis = (cells[i].attributes_json or {}).get(
                "population_share_basis", "pixels"
            )
            if basis == "pixels" and is_split_with_people(
                area_shares[position], people.get(cells[i].id, 0.0)
            ):
                pieces.append(
                    (
                        a,
                        position,
                        i,
                        coerce_to_polygonal(
                            footprints[i].intersection(overlap.region),
                            context="cell inside the boundary",
                        ),
                    )
                )
        near_by_area.append(near)
        area_shares_by_area.append(list(area_shares))
        people_shares_by_area.append(list(area_shares))

    if pieces:
        import rasterio

        from ghsci.loaders.builtins._raster_preflight import validate_raster_source

        params = RasterGridLoaderParams.model_validate(grid_result.params)
        with rasterio.open(params.source_path) as src:
            fractions = pixel_people_fractions(
                [piece for *_, piece in pieces],
                [i for _a, _position, i, _piece in pieces],
                footprints,
                src=src,
                params=params,
                source_profile=validate_raster_source(
                    src, band=params.band, source_path=str(params.source_path)
                ),
            )
        # None: no piece reaches the raster (decided per batch); keep the area shares.
        if fractions is not None:
            for (a, position, _i, _piece), fraction in zip(
                pieces, fractions, strict=True
            ):
                if fraction is not None:
                    people_shares_by_area[a][position] = fraction

    out: list[tuple[dict[str, float], dict[str, float]]] = []
    for near, area_shares, people_shares in zip(
        near_by_area, area_shares_by_area, people_shares_by_area, strict=True
    ):
        keys = [str(cells[i].id) for i in near]
        out.append((_positive(keys, area_shares), _positive(keys, people_shares)))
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
        ingestion run. The raster's bytes enter the key as ``population_sha256``."""
        from ghsci.loaders._fingerprint import sha256_files

        return canonical_digest(
            {
                "file_sha256": sha256_files(
                    [params["source_path"]],
                    error_prefix="CustomAreasLoader.source_fingerprint",
                ),
            }
        )

    @staticmethod
    def resolve_runtime_params(
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Under ``"share"``, the digest of the raster the grid read in this apply,
        from the grid's run, as ``population_sha256``: the grid's stored rows can stay
        identical while its raster's bytes change, and the people shares read those
        bytes. Nothing is fetched or hashed here; ``force_refresh`` is the grid's."""
        del force_refresh
        if params["population_border_cells"] != "share":
            return params
        return {
            **params,
            "population_sha256": upstreams["raster_grid"].source_content_sha256,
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

        try:
            checked = check_area_file(
                params.source_path,
                region=region,
                name_column=params.name_column,
                layer=params.layer,
                where=params.where,
                source_crs=params.source_crs,
                metric_crs=params.metric_crs,
            )
        except ValueError as exc:
            raise ValueError(f"CustomAreasLoader: {lower_first(str(exc))}") from exc

        cell_shares = (
            _cell_shares(upstreams["raster_grid"], [k.clipped for k in checked.areas])
            if params.population_border_cells == "share"
            else [None] * len(checked.areas)
        )

        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))
        features = []
        for kept, shares in zip(checked.areas, cell_shares, strict=True):
            clipped = kept.clipped
            attributes: dict[str, Any] = {
                "crs": "EPSG:4326",
                ANALYSED_SHARE_ATTRIBUTE: kept.analysed_share,
                FILE_OVERLAPS_ATTRIBUTE: checked.file_overlaps,
            }
            if params.planar_area:
                attributes["planar_area_km2"], attributes["planar_area_crs"] = (
                    planar_area_km2(clipped, params.metric_crs)
                )
            if shares is not None:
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
                    name=kept.name,
                    source_record_ref=f"area:{kept.row}",
                    attributes_json=attributes,
                    valid_from=ctx.started_at,
                )
            )
        return CuratedWriteBatch(
            features=features,
            details_json={
                "areas": len(features),
                "skipped_no_polygon": sum(
                    s.reason == "no_polygon" for s in checked.skipped
                ),
                "skipped_outside_region": sum(
                    s.reason == "outside_region" for s in checked.skipped
                ),
                FILE_OVERLAPS_ATTRIBUTE: checked.file_overlaps,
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
