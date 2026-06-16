"""Shared substrate for ``RasterGridLoader`` — per-raster + per-pixel + per-cell
primitives, plus the modern (default) pixel-vectorization strategy.

Pulled out of ``raster_grid.py`` so the three grid-construction strategies — the
modern ``iterate_pixels`` here and the two legacy-parity modes in
``_raster_grid_legacy`` — share one definition of: the raster-read prologue
(``open_region_window``), the per-cell write triple (``emit_cell``), and the
per-pixel value-gate (``accept_value``) + box construction (``pixel_box``) that
were inlined and copy-pasted across all three loops.

``RasterGridLoaderParams`` stays in ``raster_grid.py`` (the loader's public param
surface); these functions reference it only as a type annotation, imported under
``TYPE_CHECKING`` so this module never imports ``raster_grid`` at runtime (no
import cycle). At runtime they just read ``params`` attributes.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import shapely.geometry
import shapely.wkb
from pyproj import Geod

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.types import LoaderContext
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

_GEOD = Geod(ellps="WGS84")
# Reused at emit time to stash ``area_km2`` per pixel cell on
# ``FeatureWrite.attributes_json``. Per Slice 5 of the profiling plan
# (population_per_sqkm), precomputing area at insert time turns the
# downstream kernel's per-row pyproj call into a dict lookup.


def open_region_window(
    src: Any, params: RasterGridLoaderParams, region_polygon_4326: Any
) -> tuple[Any, Any, Any, float | None, Any]:
    """Shared raster-read prologue for all three ``grid_method`` modes: validate
    the band, resolve nodata (param override beats raster metadata), project the
    region into the raster's CRS, and read ONLY the window covering the region
    (avoid full raster reads on continent-scale tiles).

    Returns ``(band_data, window, window_transform, nodata, region_in_src)``
    where ``region_in_src`` is the region polygon in the source raster's CRS.
    """
    import pyproj
    import shapely.ops as sops
    from rasterio.windows import from_bounds

    if not 1 <= params.band <= src.count:
        raise ValueError(
            f"RasterGridLoader: band={params.band} is out of range "
            f"for {params.source_path!r} (band_count={src.count})."
        )
    nodata = params.nodata if params.nodata is not None else src.nodata

    to_src = pyproj.Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform
    region_in_src = sops.transform(to_src, region_polygon_4326)
    try:
        window = from_bounds(*region_in_src.bounds, transform=src.transform)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            f"RasterGridLoader: region bounds {region_in_src.bounds} "
            f"don't intersect raster {params.source_path!r}."
        ) from exc
    window = window.round_offsets().round_lengths()
    band_data = src.read(params.band, window=window, masked=False)
    return band_data, window, src.window_transform(window), nodata, region_in_src


def accept_value(
    raw: float, params: RasterGridLoaderParams, nodata: float | None
) -> float | None:
    """The per-pixel value gate shared by all three grid strategies.

    Reject NaN and nodata pixels, apply optional rounding (legacy GHS-POP
    convention), and reject below-``min_value_threshold`` values. Returns the
    accepted (optionally rounded) value, or ``None`` to skip the pixel.

    Each strategy used to inline this gate. ``iterate_pixels`` previously deferred
    the round + threshold past the boundary test; the emitted pixel set and the
    stored value are identical either way — every gate is an AND condition and the
    stored value is ``round(raw) if round_value else raw`` regardless of order.
    """
    if math.isnan(raw):
        return None
    if nodata is not None and raw == float(nodata):
        return None
    value = round(raw) if params.round_value else raw
    if params.min_value_threshold is not None and value < params.min_value_threshold:
        return None
    return value


def pixel_box(
    r: int,
    c: int,
    *,
    origin_x: float,
    origin_y: float,
    px_size_x: float,
    px_size_y: float,
) -> Any:
    """The pixel polygon for raster cell ``(r, c)`` given the window's pixel size
    and origin (north-up: y decreases with row). Shared by all three
    strategies."""
    minx = origin_x + c * px_size_x
    maxx = minx + px_size_x
    maxy = origin_y - r * px_size_y
    miny = maxy - px_size_y
    return shapely.geometry.box(minx, miny, maxx, maxy)


def emit_cell(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    *,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    record_ref: str,
    cell_geom_4326: Any,
    value: float,
    row: int,
    col: int,
    area_intersection_pct: float,
    extra_attrs: dict[str, Any],
    lineage_extra: dict[str, Any],
) -> tuple[FeatureWrite, ObservationWrite, RelationshipWrite]:
    """Build the per-cell ``FeatureWrite`` + ``ObservationWrite`` +
    ``spatial_containment`` ``RelationshipWrite`` triple shared by all three
    ``grid_method`` modes.

    The feature id is the deterministic UUID5 of ``record_ref`` (raster-global
    ``px_*`` / fishnet-stable ``mr_*`` / reprojection-grid ``rt_*`` — see each
    mode's record_ref derivation; do NOT change the formats, scenario replay
    depends on them). ``area_km2`` is the geodesic WGS84 area precomputed for
    downstream density kernels; ``area_intersection_pct`` is the cell∩region area
    fraction computed in the mode's working CRS (the params contract: every
    emitted cell carries it). ``extra_attrs`` / ``lineage_extra`` carry the
    mode-specific attribute and lineage tail keys.
    """
    cell_id = feature_id_for(feature_type_id, ctx.source_id, record_ref)
    area_km2 = (
        abs(float(_GEOD.geometry_area_perimeter(cell_geom_4326)[0])) / 1_000_000.0
    )
    feature = FeatureWrite(
        id=cell_id,
        feature_type_id=feature_type_id,
        type_slug="grid_cell",
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        geometry_wkb_hex=shapely.wkb.dumps(cell_geom_4326).hex().upper(),
        source_record_ref=record_ref,
        attributes_json={
            "row": row,
            "col": col,
            "area_intersection_pct": area_intersection_pct,
            "area_km2": area_km2,
            **extra_attrs,
        },
        valid_from=ctx.started_at,
    )
    observation = ObservationWrite(
        feature_id=cell_id,
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        attribute_key=params.attribute_key,
        value_type="numeric",
        value_numeric=value,
        unit=params.unit,
        valid_from=ctx.started_at,
        lineage_json={
            "source_raster_path": params.source_path,
            "band": params.band,
            **lineage_extra,
        },
    )
    relationship = RelationshipWrite(
        parent_feature_id=region_id,
        child_feature_id=cell_id,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=ctx.ingestion_run_id,
        valid_from=ctx.started_at,
    )
    return feature, observation, relationship


def cell_intersects_region(
    cell_geom_4326: Any,
    region_polygon_4326: Any,
    *,
    min_overlap_fraction: float = 0.1,
) -> bool:
    """Whether an emitted grid cell should receive the analysis-region
    containment relationship — i.e. is *reported*.

    The raster is vectorized against the buffered acquisition polygon, but
    reporting needs the unbuffered ``project_region`` descendant chain. Legacy v0
    (``_12_aggregation``) keeps a cell only when at least ``min_overlap_fraction``
    (default 0.1 = 10%) of its area falls inside the analysis region — so sliver
    cells grazing the boundary don't dilute the population-weighted city
    aggregates. Matches ``ST_Area(ST_Intersection(cell, region)) / ST_Area(cell)
    >= 0.1``. (The area ratio is taken in 4326; for a single small cell the
    projection distortion is ~constant, so the ratio matches a metric-CRS ratio.)
    """

    cell_area = float(getattr(cell_geom_4326, "area", 0.0))
    if cell_area <= 0.0:
        return False
    inter = cell_geom_4326.intersection(region_polygon_4326)
    if inter.is_empty:
        return False
    return (float(getattr(inter, "area", 0.0)) / cell_area) >= min_overlap_fraction


def iterate_pixels(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    relationship_region_polygon_4326: Any | None = None,
    relationship_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """The single raster-read pass (default ``grid_method="raster_pixels"``).
    Reproject region into raster CRS once, walk the raster's window, emit pixels
    in-region. Each pixel becomes one ``grid_cell``; cells inherit the raster's
    native tessellation.
    """
    import pyproj
    import rasterio
    import shapely.ops as sops

    cells: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []
    rel_region_polygon = relationship_region_polygon_4326 or region_polygon_4326
    rel_region_id = relationship_region_id or region_id

    with rasterio.open(params.source_path) as src:
        raster_crs = src.crs
        band_data, window, window_transform, nodata, region_in_raster = (
            open_region_window(src, params, region_polygon_4326)
        )
        to_4326 = pyproj.Transformer.from_crs(
            raster_crs, "EPSG:4326", always_xy=True
        ).transform

        px_size_x = abs(window_transform.a)
        px_size_y = abs(window_transform.e)
        origin_x = window_transform.c
        origin_y = window_transform.f
        # row/col offsets so we can convert window-local indices back to
        # raster-global coordinates. Required for stable deterministic feature
        # IDs across runs with different region windows over the same raster —
        # without this, the same physical pixel gets a new UUID5 every time the
        # region polygon shifts. Codex M10.6.4 finding #3.
        row_off = int(window.row_off)
        col_off = int(window.col_off)

        for r in range(band_data.shape[0]):
            for c in range(band_data.shape[1]):
                value = accept_value(float(band_data[r, c]), params, nodata)
                if value is None:
                    continue
                pixel_raster = pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )

                # Boundary policy.
                if params.pixel_inclusion == "centroid":
                    if not region_in_raster.contains(pixel_raster.centroid):
                        continue
                    area_pct = 1.0
                else:
                    inter = pixel_raster.intersection(region_in_raster)
                    if inter.is_empty:
                        continue
                    if pixel_raster.area > 0:
                        area_pct = inter.area / pixel_raster.area
                    else:
                        area_pct = 0.0
                    if (
                        params.min_intersection_pct is not None
                        and area_pct < params.min_intersection_pct
                    ):
                        continue

                pixel_4326 = sops.transform(to_4326, pixel_raster)
                # Raster-global pixel coordinates (NOT window-local). Stable
                # across runs irrespective of which sub-window the loader chose
                # to read.
                row_global = row_off + r
                col_global = col_off + c
                feature, observation, relationship = emit_cell(
                    ctx,
                    params,
                    feature_type_id=feature_type_id,
                    region_id=rel_region_id,
                    record_ref=f"px_{row_global}_{col_global}",
                    cell_geom_4326=pixel_4326,
                    value=value,
                    row=row_global,
                    col=col_global,
                    area_intersection_pct=area_pct,
                    extra_attrs={},
                    lineage_extra={
                        "row": row_global,
                        "col": col_global,
                        "raster_crs": str(raster_crs),
                    },
                )
                cells.append(feature)
                observations.append(observation)
                if cell_intersects_region(pixel_4326, rel_region_polygon):
                    relationships.append(relationship)

    return cells, observations, relationships


__all__ = [
    "accept_value",
    "emit_cell",
    "cell_intersects_region",
    "iterate_pixels",
    "open_region_window",
    "pixel_box",
]
