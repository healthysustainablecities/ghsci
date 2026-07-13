"""Shared substrate for ``RasterGridLoader`` — per-raster + per-pixel + per-cell
primitives, plus the modern (default) pixel-vectorization strategy.

Pulled out of ``raster_grid.py`` so both grid-construction strategies — the
default ``iterate_pixels`` here and ``metric_regular`` in
``_raster_grid_strategies`` — share one definition of: the raster-read prologue
(``open_region_window``), the per-cell write triple (``emit_cell``), and the
per-pixel value-gate (``accept_value``) + box construction (``pixel_box``).

``RasterGridLoaderParams`` stays in ``raster_grid.py`` (the loader's public param
surface); these functions reference it only as a type annotation, imported under
``TYPE_CHECKING`` so this module never imports ``raster_grid`` at runtime (no
import cycle). At runtime they just read ``params`` attributes.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import shapely.geometry
import shapely.prepared

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    geodesic_area_km2,
    to_4326_densified,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

# ``geodesic_area_km2`` is reused at emit time to stash ``area_km2`` per pixel
# cell on ``FeatureWrite.attributes_json``. Per Slice 5 of the profiling plan
# (population_per_sqkm), precomputing area at insert time turns the downstream
# kernel's per-row pyproj call into a dict lookup.


def open_region_window(
    src: Any,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    *,
    window_polygon_4326: Any | None = None,
) -> tuple[Any, Any, Any, float | None, Any]:
    """Shared raster-read prologue for both ``grid_method`` modes: validate the band,
    resolve nodata (param override beats raster metadata), project the region into the
    raster's CRS, and read ONLY the window that matters (avoid full raster reads on
    continent-scale tiles).

    ``window_polygon_4326`` extends the *read window* beyond the acquisition region
    without widening the region itself. ``metric_regular`` needs this: a fishnet cell
    straddling the acquisition boundary draws pixels from outside it, and reading only
    the region's own bounds would silently short-count that cell. It defaults to
    ``region_polygon_4326``, which is what ``raster_pixels`` wants (its cells *are*
    pixels, so they never reach past the window).

    The window is clamped to the raster's own extent, so a candidate polygon hanging
    off the edge of the data yields a smaller read rather than a shape/transform
    mismatch. Cells that end up only partially covered are caught downstream, where
    the caller can tell "outside the raster" from "nodata inside the raster".

    Returns ``(band_data, window, window_transform, nodata, region_in_src)`` where
    ``region_in_src`` is ``region_polygon_4326`` in the source raster's CRS.
    """
    import pyproj
    import shapely.ops as sops
    from rasterio.windows import Window, from_bounds

    if not 1 <= params.band <= src.count:
        raise ValueError(
            f"RasterGridLoader: band={params.band} is out of range "
            f"for {params.source_path!r} (band_count={src.count})."
        )
    nodata = params.nodata if params.nodata is not None else src.nodata

    to_src = pyproj.Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform
    region_in_src = sops.transform(to_src, region_polygon_4326)
    window_in_src = (
        region_in_src
        if window_polygon_4326 is None
        else sops.transform(to_src, window_polygon_4326)
    )
    try:
        requested = from_bounds(*window_in_src.bounds, transform=src.transform)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            f"RasterGridLoader: region bounds {window_in_src.bounds} "
            f"don't intersect raster {params.source_path!r}."
        ) from exc
    # Round outward (floor the offsets, ceil the far edge) so no partially-covered
    # pixel is dropped, then clamp into the raster. Doing the integer arithmetic here
    # rather than via round_offsets/round_lengths keeps the offsets and the lengths
    # consistent with each other — rounding them independently can shave the last row
    # or column, and `src.window_transform` would then disagree with `band_data`.
    col_off = max(0, math.floor(requested.col_off))
    row_off = max(0, math.floor(requested.row_off))
    col_end = min(src.width, math.ceil(requested.col_off + requested.width))
    row_end = min(src.height, math.ceil(requested.row_off + requested.height))
    if col_end <= col_off or row_end <= row_off:
        raise ValueError(
            f"RasterGridLoader: region bounds {window_in_src.bounds} "
            f"don't intersect raster {params.source_path!r} "
            f"(raster bounds {tuple(src.bounds)})."
        )
    window = Window(col_off, row_off, col_end - col_off, row_end - row_off)
    band_data = src.read(params.band, window=window, masked=False)
    return band_data, window, src.window_transform(window), nodata, region_in_src


def accept_value(
    raw: float, params: RasterGridLoaderParams, nodata: float | None
) -> float | None:
    """The per-pixel value gate shared by both grid strategies.

    Returns the pixel's (optionally rounded) value, or ``None`` when the pixel carries
    **no data** — NaN, or the resolved nodata sentinel.

    ``None`` means "no data here", *not* "skip this pixel" and emphatically not "zero".
    What no-data means for the emitted cell is ``params.nodata_policy``'s decision, and
    it belongs to the caller: for a population product nodata may be ocean (zero
    people), but for another raster it may be a hole in the data (unknown people), and
    conflating those is how a regional total quietly loses population.

    Configurable value *thresholds* are not applied here — they run in the ingestion
    Filter phase (``loaders/filters.py``) over the built cells, so the grid is produced
    complete and policy filtering is one uniform mechanism.
    """
    if math.isnan(raw):
        return None
    if nodata is not None and raw == float(nodata):
        return None
    return round(raw) if params.round_value else raw


def resolve_partial_nodata_value(
    params: RasterGridLoaderParams,
    *,
    valid_value_sum: float,
    record_ref: str,
    detail: str,
) -> float | None:
    """Apply ``nodata_policy`` to a cell that is short of valid raster data but *does*
    lie (partly) inside the analysis region.

    ``valid_value_sum`` is what the cell's **valid** pixels already contributed.

    Under ``"zero"`` the answer is ``valid_value_sum``, **not** ``0.0``. The NoData
    *portion* of the cell contributes nothing; the rest of the cell is untouched. This
    is the whole point, and getting it wrong is not a subtle error: returning zero for
    a cell that is 90 % populated and 10 % NoData would *delete* real population, which
    is a worse failure than the boundary rule this change replaced — that one
    mis-apportioned people at the edge, this one would erase them outright.

    ``"missing"`` yields ``None`` (the caller writes a null observation): the cell's
    population is *unknown*, because nobody can say how many people the un-modelled
    part holds. ``"error"`` never returns.

    Only ever called for cells with positive analysis-region overlap — a cell out in
    the buffer contributes nothing analytically, so its missing data is not an error.
    ``iterate_pixels`` passes ``valid_value_sum=0.0``: there, the cell *is* the pixel,
    so a NoData pixel has no valid data at all.
    """
    if params.nodata_policy == "zero":
        return valid_value_sum
    if params.nodata_policy == "missing":
        return None
    raise ValueError(
        f"RasterGridLoader: grid cell {record_ref!r} lies inside the analysis region "
        f"but {detail}. Under nodata_policy='error' (the default) that is a data "
        "provisioning failure, not a zero: summing it as zero would understate the "
        "regional population silently. Either supply a raster that covers the analysis "
        "region, or declare what this product's NoData means — nodata_policy='zero' if "
        "its documentation says NoData is unpopulated area (ocean, outside the modelled "
        "extent), or nodata_policy='missing' to record the cell as unknown and make the "
        "regional aggregate refuse to compute."
    )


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
    analysis_region_id: FeatureId,
    record_ref: str,
    cell_geom_4326: Any,
    value: float | None,
    row: int,
    col: int,
    acquisition_region_overlap_fraction: float,
    analysis_region_overlap_fraction: float,
    extra_attrs: dict[str, Any],
    lineage_extra: dict[str, Any],
) -> tuple[FeatureWrite, ObservationWrite, RelationshipWrite]:
    """Build the per-cell ``FeatureWrite`` + ``ObservationWrite`` +
    ``spatial_containment`` ``RelationshipWrite`` triple shared by both
    ``grid_method`` modes.

    The feature id is the deterministic UUID5 of ``record_ref`` (raster-global
    ``px_*`` / lattice-global ``mr_*`` — see each mode's record_ref derivation; do NOT
    change the formats, scenario replay depends on them).

    Two overlap fractions, and they are not interchangeable:

    - ``acquisition_region_overlap_fraction`` — planar, in the mode's working CRS,
      against the *buffered acquisition* polygon. A diagnostic: it says how much of the
      pixel the vectoriser had to reach for. In production, with a buffer, it is ~1.0
      for essentially every cell and carries no boundary information.
    - ``analysis_region_overlap_fraction`` — geodesic, against the *unbuffered
      ``project_region``*. **The** analytical quantity: population is extensive, so a
      boundary cell contributes its people in proportion to this. Regional population,
      regional density and every population-weighted rollup are resolved from it.

    ``value`` is ``None`` only under ``nodata_policy="missing"``, where the cell is
    real but its population is unknown: the observation is then written with
    ``quality_flag="null"`` rather than a fabricated zero.

    ``area_km2`` is the geodesic area of the *stored* footprint, so
    ``geodesic_area_km2(stored_geometry)`` and the stamped area always agree.
    """
    cell_id = feature_id_for(feature_type_id, ctx.source_id, record_ref)
    area_km2 = geodesic_area_km2(cell_geom_4326)
    feature = FeatureWrite(
        id=cell_id,
        feature_type_id=feature_type_id,
        type_slug="grid_cell",
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        geometry_wkb_hex=wkb_hex(cell_geom_4326),
        source_record_ref=record_ref,
        attributes_json={
            "row": row,
            "col": col,
            "acquisition_region_overlap_fraction": acquisition_region_overlap_fraction,
            "analysis_region_overlap_fraction": analysis_region_overlap_fraction,
            "area_km2": area_km2,
            # Stamp the cell value so the Filter phase can threshold on it
            # without re-reading the observation (e.g. population_total).
            params.attribute_key: value,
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
        # A missing value is flagged, never defaulted. Downstream, a participating
        # cell with a null population makes the regional aggregate refuse rather than
        # quietly drop the cell (which would understate the total).
        quality_flag="ok" if value is not None else "null",
        unit=params.unit,
        valid_from=ctx.started_at,
        lineage_json={
            "source_raster_path": params.source_path,
            "band": params.band,
            "nodata_policy": params.nodata_policy,
            **lineage_extra,
        },
    )
    relationship = RelationshipWrite(
        parent_feature_id=analysis_region_id,
        child_feature_id=cell_id,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=ctx.ingestion_run_id,
        valid_from=ctx.started_at,
    )
    return feature, observation, relationship


def iterate_pixels(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """The single raster-read pass (default ``grid_method="raster_pixels"``).
    Reproject the acquisition region into the raster CRS once, walk the raster's
    window, emit the pixels it covers. Each pixel becomes one ``grid_cell``; cells
    inherit the raster's native tessellation and carry the raster's exact value.

    Cells here *are* pixels, so they are always inside the raster by construction —
    the only way to be short of data is a nodata pixel, which ``nodata_policy``
    settles.
    """
    import pyproj
    import rasterio
    import shapely.ops as sops

    cells: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []
    analysis_polygon = analysis_region_polygon_4326 or region_polygon_4326
    analysis_id = analysis_region_id or region_id
    overlap = AnalysisRegionOverlap(analysis_polygon)

    with rasterio.open(params.source_path) as src:
        raster_crs = src.crs
        band_data, window, window_transform, nodata, region_in_raster = (
            open_region_window(src, params, region_polygon_4326)
        )
        to_raster = pyproj.Transformer.from_crs(
            "EPSG:4326", raster_crs, always_xy=True
        ).transform
        # A cheap raster-CRS gate for nodata pixels. Most of a coastal city's buffered
        # window is ocean, i.e. nodata; a nodata pixel out there is not an error and
        # not a cell, but proving that needs the analysis region, and reprojecting
        # every ocean pixel to 4326 just to discard it is wasted work. Prepared
        # `intersects` in the raster's own CRS answers it without any transform.
        analysis_in_raster = shapely.prepared.prep(
            sops.transform(to_raster, analysis_polygon)
        )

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

        # A pixel is a rectangle in the *raster's* CRS; in EPSG:4326 its edges curve.
        # Decide the subdivision once for the whole window, but sample it at several
        # positions: inverse-projection curvature varies across the raster, so the
        # centre pixel and a corner pixel need not agree, and one sample would not
        # establish what the rest of the grid requires. The strictest answer wins. For a
        # 100 m pixel under any sane projection every sample comes back `None` (the
        # corners already converge), so the per-pixel path pays nothing.
        rows_n, cols_n = band_data.shape[0], band_data.shape[1]
        densify_m = densify_segment_length_m(
            (
                pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                for r, c in {
                    (0, 0),
                    (0, cols_n - 1),
                    (rows_n - 1, 0),
                    (rows_n - 1, cols_n - 1),
                    (rows_n // 2, cols_n // 2),
                }
            ),
            source_crs=str(raster_crs),
        )

        for r in range(band_data.shape[0]):
            for c in range(band_data.shape[1]):
                value = accept_value(float(band_data[r, c]), params, nodata)
                pixel_raster = pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                if value is None and not analysis_in_raster.intersects(pixel_raster):
                    # Nodata out in the buffer: contributes nothing analytically, so
                    # it is neither an error nor worth storing.
                    continue

                # Acquisition-side boundary policy: which pixels are worth
                # vectorising at all. Not a boundary *weighting* rule — that is
                # fractional, and lives in analysis_overlap below.
                if params.pixel_inclusion == "centroid":
                    if not region_in_raster.contains(pixel_raster.centroid):
                        continue
                    acquisition_overlap = 1.0
                else:
                    inter = pixel_raster.intersection(region_in_raster)
                    if inter.is_empty:
                        continue
                    if pixel_raster.area > 0:
                        acquisition_overlap = inter.area / pixel_raster.area
                    else:
                        acquisition_overlap = 0.0
                    if (
                        params.min_intersection_pct is not None
                        and acquisition_overlap < params.min_intersection_pct
                    ):
                        continue

                pixel_4326 = to_4326_densified(
                    pixel_raster, source_crs=str(raster_crs), max_segment_m=densify_m
                )
                analysis_overlap = overlap.fraction(pixel_4326)

                if value is None:
                    if analysis_overlap <= 0.0:
                        continue
                    value = resolve_partial_nodata_value(
                        params,
                        # The cell IS the pixel here, so a NoData pixel has no valid
                        # data at all — there is nothing for "zero" to preserve.
                        valid_value_sum=0.0,
                        record_ref=f"px_{row_off + r}_{col_off + c}",
                        detail=(
                            "the source raster has no data there (the pixel is NaN or "
                            "at the NoData value)"
                        ),
                    )

                # Raster-global pixel coordinates (NOT window-local). Stable
                # across runs irrespective of which sub-window the loader chose
                # to read.
                row_global = row_off + r
                col_global = col_off + c
                feature, observation, relationship = emit_cell(
                    ctx,
                    params,
                    feature_type_id=feature_type_id,
                    analysis_region_id=analysis_id,
                    record_ref=f"px_{row_global}_{col_global}",
                    cell_geom_4326=pixel_4326,
                    value=value,
                    row=row_global,
                    col=col_global,
                    acquisition_region_overlap_fraction=acquisition_overlap,
                    analysis_region_overlap_fraction=analysis_overlap,
                    extra_attrs={},
                    lineage_extra={
                        "row": row_global,
                        "col": col_global,
                        "raster_crs": str(raster_crs),
                    },
                )
                cells.append(feature)
                observations.append(observation)
                # Analytical containment: every cell with *any* overlap is in the
                # region, weighted by how much. The old >= 0.1 membership test is
                # gone — it made a 9.9% cell contribute nothing and a 10.1% cell
                # contribute everything.
                if analysis_overlap > 0.0:
                    relationships.append(relationship)

    return cells, observations, relationships


__all__ = [
    "accept_value",
    "emit_cell",
    "iterate_pixels",
    "open_region_window",
    "pixel_box",
    "resolve_partial_nodata_value",
]
