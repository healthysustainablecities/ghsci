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

import shapely
import shapely.geometry

from ghsci.loaders.builtins._grid_allocation import (
    MAX_MATERIALIZED_GRID_CELLS,
    allocate_off_frame,
)
from ghsci.loaders.builtins._grid_registry import GridDefinition
from ghsci.loaders.builtins._raster_grid_core import emit_cell
from ghsci.loaders.builtins._raster_preflight import validate_raster_source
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
    candidate_count = len(rows) * len(cols)
    if candidate_count > MAX_MATERIALIZED_GRID_CELLS:
        raise ValueError(
            "RasterGridLoader: metric_regular would materialise "
            f"{candidate_count:,} candidate cells, over the "
            f"{MAX_MATERIALIZED_GRID_CELLS:,} city-scale ceiling. Use a coarser grid, a "
            "smaller region, or staged continental processing."
        )

    candidate_cells: list[tuple[int, int, Any]] = []  # (col, row, cell_metric)
    acquisition_fractions: list[float] = []
    for row in rows:
        for col in cols:
            cell_metric = shapely.geometry.box(*grid_definition.cell_bounds(row, col))
            intersection_area = cell_metric.intersection(region_metric).area
            if intersection_area > 0.0:
                candidate_cells.append((col, row, cell_metric))
                acquisition_fractions.append(intersection_area / cell_metric.area)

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

    with rasterio.open(params.source_path) as src:
        validate_raster_source(
            src,
            band=params.band,
            source_path=str(params.source_path),
        )
        cell_geometries = [cell for _col, _row, cell in candidate_cells]
        record_refs = [f"m{grid_id}_{row}_{col}" for col, row, _cell in candidate_cells]
        cells_4326 = [cell_footprint_4326(cell) for cell in cell_geometries]
        analysis_fractions, areas_km2 = overlap.evaluate(cells_4326)
        allocations = allocate_off_frame(
            cell_geometries,
            src=src,
            grid_crs=grid_crs,
            params=params,
            analysis_overlaps=analysis_fractions,
            record_refs=record_refs,
        )
        for (
            (col, row, _cell_metric),
            record_ref,
            cell_4326,
            analysis_overlap,
            area_km2,
            allocation,
            acquisition_overlap,
        ) in zip(
            candidate_cells,
            record_refs,
            cells_4326,
            analysis_fractions,
            areas_km2,
            allocations,
            acquisition_fractions,
            strict=True,
        ):
            feature, observation, relationship = emit_cell(
                ctx,
                params,
                feature_type_id=feature_type_id,
                analysis_region_id=analysis_id,
                record_ref=record_ref,
                cell_geom_4326=cell_4326,
                value=allocation.value,
                row=row,
                col=col,
                acquisition_region_overlap_fraction=acquisition_overlap,
                analysis_region_overlap_fraction=analysis_overlap,
                extra_attrs={
                    "grid_method": "metric_regular",
                    "grid_id": grid_id,
                    "cell_key": grid_definition.cell_key(row, col),
                    "grid_size_m": gsize,
                },
                lineage_extra={
                    "grid_method": "metric_regular",
                    "grid_id": grid_id,
                    "grid_size_m": gsize,
                    "grid_crs": grid_crs,
                    "allocation": "off_frame_coverage_fraction",
                    "valid_pixels": allocation.valid_pixels,
                    "nodata_pixels": allocation.nodata_pixels,
                    "outside_pixels": allocation.outside_pixels,
                },
                precomputed_area_km2=area_km2,
            )
            cells.append(feature)
            observations.append(observation)
            # Analytical containment: every cell with *any* overlap is in the region,
            # weighted by how much.
            if relationship is not None:
                relationships.append(relationship)

    return cells, observations, relationships
