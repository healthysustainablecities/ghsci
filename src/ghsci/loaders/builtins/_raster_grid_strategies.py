"""Alternative grid-construction strategy for ``RasterGridLoader``.

``emit_metric_regular_grid`` (``grid_method="metric_regular"``) builds a regular
``grid_size_m`` metric fishnet over the region and assigns each cell the
**area-weighted** sum of the raster pixels it covers — a uniform, mass-conserving
analysis grid decoupled from the raster's native resolution. Split out of
``raster_grid.py`` so the default raster-native vectorized path and the loader
contract stay lean.

Shares the exactextract-backed fractional allocator with canonical off-frame
allocation, so mask, NoData, extent, and coverage rules have one implementation.
``RasterGridLoaderParams`` is referenced only as a type annotation
(``TYPE_CHECKING`` import) so this module never imports ``raster_grid`` at runtime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ghsci.loaders.builtins._grid_allocation import (
    MAX_MATERIALIZED_GRID_CELLS,
    allocate_off_frame,
    estimate_retained_cells,
    population_shares,
)
from ghsci.loaders.builtins._grid_candidates import intersecting_grid_cells
from ghsci.loaders.builtins._grid_registry import GridDefinition
from ghsci.loaders.builtins._raster_grid_core import representative_cells
from ghsci.loaders.builtins._raster_grid_emit import emit_grid_cells_columnar
from ghsci.loaders.builtins._raster_preflight import validate_raster_source
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import (
    AnalysisRegionOverlap,
    densify_segment_length_m,
    resolve_metric_crs,
    to_4326_densified,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams


def emit_metric_regular_grid_columnar(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: FeatureId | None = None,
) -> ColumnarCuratedBatch:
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
    ``analysis_region_overlap_fraction``: full-cell value here, and there the share
    of the cell's population inside the region, measured on the source pixels
    (``_grid_allocation.population_shares``), never assumed even across the cell.

    The lattice is anchored to the fixed numeric origin ``(0, 0)`` of ``grid_crs``, so
    a cell's identity depends only on ``grid_crs`` and ``grid_size_m``. Anchoring it to
    a region's bounds (as it used to) meant every cell was renumbered whenever the
    buffer changed — or whenever the region boundary was nudged by a metre.
    """
    import pyproj
    import rasterio
    import shapely.ops as sops

    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    analysis_id = region_id if analysis_region_id is None else analysis_region_id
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
    grid_definition = GridDefinition(crs=grid_crs, cell_size_m=gsize)
    grid_id = grid_definition.grid_id

    # Global lattice indices off the CRS origin, using GridDefinition's one canonical
    # convention: columns increase eastward and rows increase southward. Deriving rows
    # independently as floor(y / size) used the opposite (northward) convention while
    # still stamping GridDefinition.cell_key(row, col), so the key named a different
    # physical square than the emitted geometry.
    min_x, min_y, max_x, max_y = region_metric.bounds
    top_row, left_col = grid_definition.indices_for(min_x, max_y)
    bottom_row, right_col = grid_definition.indices_for(max_x, min_y)
    rows = range(top_row, bottom_row + 1)
    cols = range(left_col, right_col + 1)
    # The memory ceiling guards what the batch RETAINS — cells intersecting the
    # region polygon — so estimate from the polygon's area and perimeter, not
    # the bbox row×col product: a city in a diagonal bbox (Mexico City) burns
    # bbox corners on sierra and desert that cost loop time but zero retention.
    estimated_retained = estimate_retained_cells(
        region_metric.area, region_metric.length, gsize
    )
    if estimated_retained > MAX_MATERIALIZED_GRID_CELLS:
        raise ValueError(
            "RasterGridLoader: metric_regular would retain an estimated "
            f"{estimated_retained:,} grid cells, over the "
            f"{MAX_MATERIALIZED_GRID_CELLS:,} city-scale ceiling. Use a coarser grid, a "
            "smaller region, or staged continental processing."
        )
    # Separate CPU bound on the scan itself: the fishnet loop still visits every
    # bbox cell, and a degenerate region (a long sliver, an adversarial WKT) can
    # pass the area check with an enormous bbox. 16× the memory ceiling is a few
    # minutes of shapely work, not hours.
    candidate_count = len(rows) * len(cols)
    if candidate_count > 16 * MAX_MATERIALIZED_GRID_CELLS:
        raise ValueError(
            "RasterGridLoader: metric_regular would scan "
            f"{candidate_count:,} bounding-box cells for an estimated "
            f"{estimated_retained:,} retained — the region's shape makes the "
            "fishnet scan intractable at this grain. Use a coarser grid or a "
            "more compact region."
        )

    candidate_cells, acquisition_fractions = intersecting_grid_cells(
        grid_definition, rows, cols, region_metric
    )

    if not candidate_cells:
        return emit_grid_cells_columnar(
            ctx,
            params,
            feature_type_id=feature_type_id,
            analysis_region_id=analysis_id,
            record_refs=[],
            geometries_4326=[],
            values=[],
            rows=[],
            cols=[],
            acquisition_overlap_fractions=[],
            analysis_overlap_fractions=[],
            areas_km2=[],
            extra_attributes=[],
            lineage_extras=[],
        )

    # A fishnet cell is a square in `grid_crs`; in EPSG:4326 its edges curve. Decide the
    # subdivision once for the lattice, but sample it at several positions: curvature
    # varies across the grid, so the cell in the middle and the cells at the corners of
    # the extent need not agree, and taking the first candidate would only tell us what
    # *it* needs. The strictest answer wins. (For a 100 m cell in UTM every sample comes
    # back `None`: the corners already converge, so nothing is subdivided and nothing is
    # stored that wasn't before.)
    grid_densify_m = densify_segment_length_m(
        representative_cells(candidate_cells), source_crs=grid_crs
    )

    def cell_footprint_4326(cell_metric: Any) -> Any:
        return to_4326_densified(
            cell_metric, source_crs=grid_crs, max_segment_m=grid_densify_m
        )

    with rasterio.open(params.source_path) as src:
        source_profile = validate_raster_source(
            src,
            band=params.band,
            source_path=str(params.source_path),
        )
        cell_geometries = [cell for _row, _col, cell in candidate_cells]
        record_refs = [f"m{grid_id}_{row}_{col}" for row, col, _cell in candidate_cells]
        cells_4326 = [cell_footprint_4326(cell) for cell in cell_geometries]
        analysis_fractions, areas_km2 = overlap.evaluate(cells_4326)
        allocations = allocate_off_frame(
            cell_geometries,
            src=src,
            grid_crs=grid_crs,
            params=params,
            analysis_overlaps=analysis_fractions,
            record_refs=record_refs,
            source_profile=source_profile,
        )
        shares = population_shares(
            cells_4326,
            analysis_fractions,
            allocations,
            region_4326=overlap.region,
            src=src,
            params=params,
            source_profile=source_profile,
        )
    return emit_grid_cells_columnar(
        ctx,
        params,
        feature_type_id=feature_type_id,
        analysis_region_id=analysis_id,
        record_refs=record_refs,
        geometries_4326=cells_4326,
        values=[allocation.value for allocation in allocations],
        rows=[row for row, _col, _cell in candidate_cells],
        cols=[col for _row, col, _cell in candidate_cells],
        acquisition_overlap_fractions=acquisition_fractions,
        analysis_overlap_fractions=analysis_fractions,
        areas_km2=areas_km2,
        extra_attributes=[
            {
                "grid_method": "metric_regular",
                "grid_id": grid_id,
                "cell_key": grid_definition.cell_key(row, col),
                "grid_size_m": gsize,
            }
            for row, col, _cell in candidate_cells
        ],
        lineage_extras=[
            {
                "grid_method": "metric_regular",
                "grid_id": grid_id,
                "grid_size_m": gsize,
                "grid_crs": grid_crs,
                "allocation": "off_frame_coverage_fraction",
                "valid_pixels": allocation.valid_pixels,
                "nodata_pixels": allocation.nodata_pixels,
                "outside_pixels": allocation.outside_pixels,
            }
            for allocation in allocations
        ],
        population_shares=shares,
    )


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
    """Compatibility row view over the single columnar implementation."""
    rows = emit_metric_regular_grid_columnar(
        ctx,
        params,
        region_polygon_4326,
        feature_type_id,
        region_id,
        analysis_region_polygon_4326=analysis_region_polygon_4326,
        analysis_region_id=analysis_region_id,
    ).materialize()
    return list(rows.features), list(rows.observations), list(rows.relationships)


__all__ = ["emit_metric_regular_grid", "emit_metric_regular_grid_columnar"]
