"""Alternative grid-construction strategy for ``RasterGridLoader``.

``emit_metric_regular_grid`` (``grid_method="metric_regular"``) builds a regular
``grid_size_m`` metric fishnet over the region and assigns each cell the
**area-weighted** sum of the raster pixels it covers — a uniform, mass-conserving
analysis grid decoupled from the raster's native resolution. Split out of
``raster_grid.py`` so the default raster-native path
(``_raster_grid_core.iterate_pixels``) and the loader contract stay lean.

Shares the substrate in ``_raster_grid_core`` (``open_region_window`` /
``emit_cell`` / ``accept_value`` / ``pixel_box``). ``RasterGridLoaderParams`` is
referenced only as a type annotation (``TYPE_CHECKING`` import) so this module
never imports ``raster_grid`` at runtime.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import shapely
import shapely.geometry

from ghsci.loaders.builtins._raster_grid_core import (
    accept_value,
    emit_cell,
    open_region_window,
    pixel_box,
    resolve_partial_nodata_value,
)
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    geodesic_area_km2,
    geodesic_polygonal_area_km2,
    resolve_metric_crs,
    to_4326_densified,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

_COVERAGE_RTOL = 1e-6
"""How short of complete raster coverage a cell may fall before we call it short.

Pure float slack on a ratio of two geodesic areas — not a policy knob."""


def _representative_cells(
    candidate_cells: list[tuple[int, int, Any]],
) -> list[Any]:
    """Cells at the extremes of the lattice plus its middle.

    Projection curvature varies with position, so the subdivision one cell needs does
    not bound what the rest of the grid needs. Sampling the corners of the extent and
    its centre is what makes the convergence check say something about the grid rather
    than about ``candidate_cells[0]``."""
    cols = [c for c, _r, _g in candidate_cells]
    rows = [r for _c, r, _g in candidate_cells]
    min_col, max_col = min(cols), max(cols)
    min_row, max_row = min(rows), max(rows)
    mid_col, mid_row = (min_col + max_col) // 2, (min_row + max_row) // 2
    wanted = {
        (min_col, min_row),
        (min_col, max_row),
        (max_col, min_row),
        (max_col, max_row),
        (mid_col, mid_row),
    }
    by_index = {(c, r): geom for c, r, geom in candidate_cells}
    sampled = [by_index[key] for key in wanted if key in by_index]
    # A sparse lattice may have no cell at a corner of the bounding box (the region is
    # not a rectangle); never return empty.
    return sampled or [candidate_cells[0][2]]


def emit_metric_regular_grid(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """Regular metric fishnet grid construction (``grid_method="metric_regular"``).

    Build a regular ``grid_size_m × grid_size_m`` fishnet in ``grid_crs``; for each
    cell, assign the **area-weighted** sum of the raster pixels covering it; emit one
    ``grid_cell`` per fishnet cell plus one observation carrying that value.

    ``population_total`` is the population of the **complete** cell. The cell is never
    clipped to a region before its value is summed — and this is load-bearing, not a
    detail. Clipping it (as this strategy used to) makes ``population_total`` mean
    different things depending on ``buffer_m``: with a buffer, an analysis-boundary
    cell sits well inside the acquisition polygon and the clip does nothing; without
    one, the value arrives already boundary-discounted, and the fractional coverage
    weighting applied downstream would discount it a *second* time. It also broke
    grid-grain density, which divides by the **full** cell's area.

    Boundary treatment therefore lives entirely downstream, in
    ``analysis_region_overlap_fraction``: full-cell value here, fractional weight
    there.

    The lattice is anchored to the fixed numeric origin ``(0, 0)`` of ``grid_crs``, so
    a cell's identity depends only on ``grid_crs`` and ``grid_size_m``. Anchoring it to
    a region's bounds (as it used to) meant every cell was renumbered whenever the
    buffer changed — or whenever the region boundary was nudged by a metre.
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

    # The fishnet's metric CRS: explicit ``grid_crs`` when set, else the region's
    # auto-picked local UTM zone (same resolution every derived layer uses).
    grid_crs = resolve_metric_crs(region_polygon_4326, params.grid_crs)

    # ---- Step 1: build the fishnet in grid_crs --------
    to_metric = pyproj.Transformer.from_crs(
        "EPSG:4326", grid_crs, always_xy=True
    ).transform
    region_metric = sops.transform(to_metric, region_polygon_4326)
    if params.grid_size_m is None:
        raise ValueError("grid_size_m is required for the metric fishnet grid mode")
    gsize = float(params.grid_size_m)

    # Global lattice indices off the CRS origin. `col` owns x in
    # [col*gsize, (col+1)*gsize), likewise `row` for y — so the same physical square
    # keeps the same (row, col), and the same UUID5, no matter which region, buffer or
    # revision brought us here.
    min_x, min_y, max_x, max_y = region_metric.bounds
    col_start = math.floor(min_x / gsize)
    col_stop = math.ceil(max_x / gsize)
    row_start = math.floor(min_y / gsize)
    row_stop = math.ceil(max_y / gsize)

    candidate_cells: list[tuple[int, int, Any]] = []  # (col, row, cell_metric)
    for row in range(row_start, row_stop):
        for col in range(col_start, col_stop):
            cell_metric = shapely.geometry.box(
                col * gsize, row * gsize, (col + 1) * gsize, (row + 1) * gsize
            )
            if cell_metric.intersects(region_metric):
                candidate_cells.append((col, row, cell_metric))

    if not candidate_cells:
        return cells, observations, relationships

    # A fishnet cell is a square in `grid_crs`; in EPSG:4326 its edges curve. Decide the
    # subdivision once for the lattice, but sample it at several positions: curvature
    # varies across the grid, so the cell in the middle and the cells at the corners of
    # the extent need not agree, and taking the first candidate would only tell us what
    # *it* needs. The strictest answer wins. (For a 100 m cell in UTM every sample comes
    # back `None`: the corners already converge, so nothing is subdivided and nothing is
    # stored that wasn't before.)
    grid_densify_m = densify_segment_length_m(
        _representative_cells(candidate_cells), source_crs=grid_crs
    )

    def cell_footprint_4326(cell_metric: Any) -> Any:
        return to_4326_densified(
            cell_metric, source_crs=grid_crs, max_segment_m=grid_densify_m
        )

    def densified_in_grid(cell_metric: Any) -> Any:
        if grid_densify_m is None:
            return cell_metric
        return shapely.segmentize(cell_metric, max_segment_length=grid_densify_m)

    # ---- Step 2: read the raster over the CANDIDATE-CELL extent ----
    # Not the region's extent: a cell straddling the acquisition boundary draws pixels
    # from beyond it, and a window stopping at the region would silently short-count
    # that cell — the very failure the full-cell rule exists to prevent. Bounds are
    # taken from the lattice (which encloses every candidate exactly), densified so the
    # projected box's bbox still encloses the true curved footprint.
    lattice_metric = shapely.geometry.box(
        col_start * gsize, row_start * gsize, col_stop * gsize, row_stop * gsize
    )
    window_polygon_4326 = to_4326_densified(
        lattice_metric, source_crs=grid_crs, max_segment_m=gsize
    )

    with rasterio.open(params.source_path) as src:
        raster_crs = str(src.crs)
        # Acquisition candidacy is decided in grid_crs (step 1), so the region in the
        # raster's CRS is not needed here.
        band_data, _window, window_transform, nodata, _region_in_raster = (
            open_region_window(
                src,
                params,
                region_polygon_4326,
                window_polygon_4326=window_polygon_4326,
            )
        )
        metric_to_raster = pyproj.Transformer.from_crs(
            grid_crs, src.crs, always_xy=True
        ).transform
        px_size_x = abs(window_transform.a)
        px_size_y = abs(window_transform.e)
        origin_x = window_transform.c
        origin_y = window_transform.f
        raster_extent = shapely.geometry.box(*src.bounds)

        raster_densify_m = densify_segment_length_m(
            pixel_box(
                0,
                0,
                origin_x=origin_x,
                origin_y=origin_y,
                px_size_x=px_size_x,
                px_size_y=px_size_y,
            ),
            source_crs=raster_crs,
        )

        def raster_area_km2(geom_in_raster_crs: Any) -> float:
            """Geodesic area of a raster-CRS geometry.

            Every area in the redistribution goes through here. The old code took raw
            planar Shapely areas in the raster's own CRS with a single global
            `pixel_area` constant — which is simply wrong for a geographic raster
            (EPSG:4326 pixels shrink with latitude), and only ever "fine" for an
            equal-area one.
            """
            return geodesic_polygonal_area_km2(
                to_4326_densified(
                    geom_in_raster_crs,
                    source_crs=raster_crs,
                    max_segment_m=raster_densify_m,
                )
            )

        # ---- Step 3: index the valid pixels -----------------
        from shapely.strtree import STRtree

        pixel_polys: list[Any] = []
        pixel_values: list[float] = []
        pixel_areas: list[float] = []  # geodesic, per pixel — NOT one shared constant
        for r in range(band_data.shape[0]):
            for c in range(band_data.shape[1]):
                value = accept_value(float(band_data[r, c]), params, nodata)
                if value is None:
                    continue  # nodata: absent from the index, so it shows up as
                    # missing *coverage* below rather than as a silent zero.
                poly = pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                pixel_polys.append(poly)
                pixel_values.append(value)
                pixel_areas.append(raster_area_km2(poly))

        pixel_tree = STRtree(pixel_polys) if pixel_polys else None

        # ---- Step 4: per-cell area-weighted sum + emit -----
        for col, row, cell_metric in candidate_cells:
            record_ref = f"mr_{row}_{col}"
            cell_4326 = cell_footprint_4326(cell_metric)
            analysis_overlap = overlap.fraction(cell_4326)
            cell_area_km2 = geodesic_area_km2(cell_4326)
            cell_raster = sops.transform(
                metric_to_raster, densified_in_grid(cell_metric)
            )

            value_sum = 0.0
            covered_km2 = 0.0
            candidate_idxs = (
                pixel_tree.query(cell_raster, predicate="intersects")
                if pixel_tree is not None
                else ()
            )
            for ci in candidate_idxs:
                index = int(ci)
                pixel_area_km2 = pixel_areas[index]
                if pixel_area_km2 <= 0.0:
                    continue
                inter = pixel_polys[index].intersection(cell_raster)
                if inter.is_empty:
                    continue
                inter_km2 = raster_area_km2(inter)
                value_sum += pixel_values[index] * (inter_km2 / pixel_area_km2)
                covered_km2 += inter_km2

            if len(candidate_idxs) == 0 and analysis_overlap <= 0.0:
                # A buffer-only cell with no data under it: contributes nothing
                # analytically, so it is neither an error nor worth storing.
                continue

            cell_value: float | None = value_sum
            if analysis_overlap > 0.0 and covered_km2 < cell_area_km2 * (
                1.0 - _COVERAGE_RTOL
            ):
                # The cell is analytically in play but not fully backed by data.
                # Distinguish "the raster stops here" (always a provisioning failure —
                # your population product does not cover your study area) from "the
                # raster says nodata here" (whatever the product documents it to mean).
                extent_km2 = raster_area_km2(cell_raster.intersection(raster_extent))
                if extent_km2 < cell_area_km2 * (1.0 - _COVERAGE_RTOL):
                    raise ValueError(
                        f"RasterGridLoader: grid cell {record_ref!r} lies inside the "
                        f"analysis region but extends beyond the raster "
                        f"{params.source_path!r} (raster bounds {tuple(src.bounds)}; "
                        f"only {extent_km2 / cell_area_km2:.1%} of the cell is "
                        "covered). The population raster does not cover the analysis "
                        "region. Counting the missing part as zero people would "
                        "understate the regional total silently."
                    )
                # `value_sum` is what the cell's VALID pixels contributed. Under
                # "zero" it survives untouched — only the NoData portion contributes
                # nothing. Overwriting it with 0.0 (as this did) deleted real
                # population from every part-NoData cell.
                cell_value = resolve_partial_nodata_value(
                    params,
                    valid_value_sum=value_sum,
                    record_ref=record_ref,
                    detail=(
                        f"only {covered_km2 / cell_area_km2:.1%} of it is backed by "
                        "valid raster pixels (the rest is NoData)"
                    ),
                )

            inter_metric = cell_metric.intersection(region_metric)
            acquisition_overlap = (
                inter_metric.area / cell_metric.area if cell_metric.area > 0 else 0.0
            )
            feature, observation, relationship = emit_cell(
                ctx,
                params,
                feature_type_id=feature_type_id,
                analysis_region_id=analysis_id,
                record_ref=record_ref,
                cell_geom_4326=cell_4326,
                value=cell_value,
                row=row,
                col=col,
                acquisition_region_overlap_fraction=acquisition_overlap,
                analysis_region_overlap_fraction=analysis_overlap,
                extra_attrs={
                    "grid_method": "metric_regular",
                    "grid_size_m": gsize,
                },
                lineage_extra={
                    "grid_method": "metric_regular",
                    "grid_size_m": gsize,
                    "grid_crs": grid_crs,
                },
            )
            cells.append(feature)
            observations.append(observation)
            # Analytical containment: every cell with *any* overlap is in the region,
            # weighted by how much.
            if analysis_overlap > 0.0:
                relationships.append(relationship)

    return cells, observations, relationships
