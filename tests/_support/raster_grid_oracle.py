"""The plain per-pixel loop the vectorized raster grid is compared with."""

from __future__ import annotations

from typing import Any

import shapely.prepared

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._raster_grid_core import (
    accept_value,
    open_region_window,
    pixel_box,
    resolve_partial_nodata_value,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    geodesic_area_km2,
    to_4326_densified,
)
from ghsci.spatial.geo import transform_coords
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite


def emit_cell(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    *,
    feature_type_id: FeatureTypeId,
    analysis_region_id: FeatureId,
    record_ref: str,
    cell_geom_4326: Any,
    row: int,
    col: int,
    acquisition_region_overlap_fraction: float,
    analysis_region_overlap_fraction: float,
    extra_attrs: dict[str, Any],
    precomputed_area_km2: float | None = None,
) -> tuple[FeatureWrite, RelationshipWrite | None]:
    """Build the per-cell ``FeatureWrite`` and ``spatial_containment``
    ``RelationshipWrite`` shared by both ``grid_method`` modes.

    The feature id is the deterministic UUID5 of ``record_ref``. Raster-native
    references use global pixel indices; allocated-grid references include the
    normalized grid digest plus lattice indices.

    Two overlap fractions, and they are not interchangeable:

    - ``acquisition_region_overlap_fraction`` — planar, in the mode's working CRS,
      against the *buffered acquisition* polygon. A diagnostic: it says how much of the
      pixel the vectoriser had to reach for. In production, with a buffer, it is ~1.0
      for essentially every cell and carries no boundary information.
    - ``analysis_region_overlap_fraction`` — the share of the cell's population inside
      the *unbuffered ``project_region``*. **The** analytical quantity: population is
      extensive, so a boundary cell contributes its people in proportion to this.
      Regional population, regional density and every population-weighted rollup are
      resolved from it. Here a cell is one source pixel, so the share is its geodesic
      area fraction (``analysis_region_area_fraction``, stamped alongside).

    ``area_km2`` is the geodesic area of the *stored* footprint, so
    ``geodesic_area_km2(stored_geometry)`` and the stamped area always agree.

    The cell's value is never an attribute: it is in the grid's layer, and a feature
    that held it would be another feature on every new vintage (ADR 0002).
    """
    cell_id = feature_id_for(feature_type_id, ctx.source_id, record_ref)
    # ``precomputed_area_km2`` lets the vectorised path reuse the geodesic area
    # ``AnalysisRegionOverlap.evaluate`` already computed (the fraction denominator),
    # instead of paying a second per-cell ``Geod`` call here. For a valid single-polygon
    # cell — every cell the pixel path builds — it equals ``geodesic_area_km2`` exactly.
    area_km2 = (
        geodesic_area_km2(cell_geom_4326)
        if precomputed_area_km2 is None
        else precomputed_area_km2
    )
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
            "analysis_region_area_fraction": analysis_region_overlap_fraction,
            # Cells are pixels of the raster read: the area fraction is the share.
            # A resampled run is restamped in ``derive_columnar``.
            "population_share_basis": "area",
            "area_km2": area_km2,
            **extra_attrs,
        },
        valid_from=ctx.started_at,
    )
    relationship = (
        RelationshipWrite(
            parent_feature_id=analysis_region_id,
            child_feature_id=cell_id,
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=ctx.ingestion_run_id,
            valid_from=ctx.started_at,
        )
        if analysis_region_overlap_fraction > 0.0
        else None
    )
    return feature, relationship


def iterate_pixels_scalar_reference(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[float | None], list[RelationshipWrite]]:
    """Test oracle for ``iterate_pixels_vectorized_columnar``: the cells, their
    values and the containment edges, from a deliberately simple single-read loop.

    Reproject the acquisition region into the raster CRS once, walk the raster's
    window, emit the pixels it covers. Each pixel becomes one ``grid_cell``; cells
    inherit the raster's native tessellation and carry the raster's exact value.

    Cells here *are* pixels, so they are always inside the raster by construction —
    the only way to be short of data is a nodata pixel, which ``nodata_policy``
    settles.
    """
    import pyproj
    import rasterio

    cells: list[FeatureWrite] = []
    values: list[float | None] = []
    relationships: list[RelationshipWrite] = []
    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    analysis_id = region_id if analysis_region_id is None else analysis_region_id
    overlap = AnalysisRegionOverlap(analysis_polygon)

    with rasterio.open(params.source_path) as src:
        raster_crs = src.crs
        band_data, window, window_transform, region_in_raster = open_region_window(
            src, params, region_polygon_4326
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
            transform_coords(analysis_polygon, to_raster)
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
                # ``open_region_window`` already decoded mask/NoData/scale/offset and
                # normalised invalid samples to NaN. Comparing the decoded value with
                # the raw NoData sentinel again could discard a legitimate scaled value.
                value = accept_value(float(band_data[r, c]), params)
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
                    if inter.is_empty or inter.area <= 0.0:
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
                feature, relationship = emit_cell(
                    ctx,
                    params,
                    feature_type_id=feature_type_id,
                    analysis_region_id=analysis_id,
                    record_ref=f"px_{row_global}_{col_global}",
                    cell_geom_4326=pixel_4326,
                    row=row_global,
                    col=col_global,
                    acquisition_region_overlap_fraction=acquisition_overlap,
                    analysis_region_overlap_fraction=analysis_overlap,
                    extra_attrs={},
                )
                cells.append(feature)
                values.append(value)
                # Analytical containment: every cell with *any* overlap is in the
                # region, weighted by how much. The old >= 0.1 membership test is
                # gone — it made a 9.9% cell contribute nothing and a 10.1% cell
                # contribute everything.
                if relationship is not None:
                    relationships.append(relationship)

    return cells, values, relationships
