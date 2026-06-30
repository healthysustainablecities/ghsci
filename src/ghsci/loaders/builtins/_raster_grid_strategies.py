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

from typing import TYPE_CHECKING, Any

import shapely.geometry

from ghsci.loaders.builtins._raster_grid_core import (
    accept_value,
    cell_intersects_region,
    emit_cell,
    open_region_window,
    pixel_box,
)
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import resolve_metric_crs
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams


def emit_metric_regular_grid(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    relationship_region_polygon_4326: Any | None = None,
    relationship_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """Regular metric fishnet grid construction (``grid_method="metric_regular"``).

    Build a regular ``grid_size_m × grid_size_m`` fishnet over the region polygon
    in ``grid_crs``; for each cell, compute an **area-weighted** sum of
    raster pixels that intersect it; emit one ``grid_cell`` per fishnet cell + one
    observation carrying the area-weighted ``attribute_key`` value:

    - Build the fishnet as shapely boxes in ``grid_crs``
    - Read the raster once over the bounded window
    - For each cell, intersect with all overlapping pixel polygons in the
      raster's CRS; contribution = ``pixel_value × (intersection_area /
      pixel_area)``
    - Sum contributions per cell

    Trade-off vs ``raster_pixels``: this emits cells aligned to a stable metric
    grid (fixed square size, comparable across regions) rather than to the
    raster's native (Mollweide-distorted) pixel layout, at the cost of an
    area-weighting pass. (The area-weighted assignment matches the GHSCI v0 100 m
    grid.)
    """
    import math

    import pyproj
    import rasterio
    import shapely.ops as sops

    cells: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []
    rel_region_polygon = relationship_region_polygon_4326 or region_polygon_4326
    rel_region_id = relationship_region_id or region_id

    # The fishnet's metric CRS: explicit ``grid_crs`` when set, else the region's
    # auto-picked local UTM zone (same resolution every derived layer uses).
    grid_crs = resolve_metric_crs(region_polygon_4326, params.grid_crs)

    # ---- Step 1: build the fishnet in grid_crs --------
    to_metric = pyproj.Transformer.from_crs(
        "EPSG:4326", grid_crs, always_xy=True
    ).transform
    to_4326 = pyproj.Transformer.from_crs(
        grid_crs, "EPSG:4326", always_xy=True
    ).transform
    region_metric = sops.transform(to_metric, region_polygon_4326)
    min_x, min_y, max_x, max_y = region_metric.bounds
    if params.grid_size_m is None:
        raise ValueError("grid_size_m is required for the metric fishnet grid mode")
    gsize = float(params.grid_size_m)
    # Snap origin to multiples of gsize so re-applies produce
    # deterministic cell ids (legacy uses ST_SnapToGrid).
    min_x = math.floor(min_x / gsize) * gsize
    min_y = math.floor(min_y / gsize) * gsize
    n_cols = int(math.ceil((max_x - min_x) / gsize))
    n_rows = int(math.ceil((max_y - min_y) / gsize))

    # Pre-build candidate cells whose bbox intersects the region.
    candidate_cells: list[tuple[int, int, Any]] = []  # (col, row, cell_metric)
    for row in range(n_rows):
        for col in range(n_cols):
            cx0 = min_x + col * gsize
            cx1 = cx0 + gsize
            cy0 = min_y + row * gsize
            cy1 = cy0 + gsize
            cell_metric = shapely.geometry.box(cx0, cy0, cx1, cy1)
            # Cheap pre-filter: bbox overlap; precise intersect
            # check below before emission.
            if cell_metric.intersects(region_metric):
                candidate_cells.append((col, row, cell_metric))

    if not candidate_cells:
        return cells, observations, relationships

    # ---- Step 2: read raster + build pixel-area index -------
    with rasterio.open(params.source_path) as src:
        band_data, _window, window_transform, nodata, region_in_raster = (
            open_region_window(src, params, region_polygon_4326)
        )
        metric_to_raster = pyproj.Transformer.from_crs(
            grid_crs, src.crs, always_xy=True
        ).transform
        px_size_x = abs(window_transform.a)
        px_size_y = abs(window_transform.e)
        origin_x = window_transform.c
        origin_y = window_transform.f
        pixel_area = px_size_x * px_size_y

        # Per-cell area-weighted accumulation.
        from shapely.strtree import STRtree

        # Build pixel-polygon list once (in raster CRS) for STRtree.
        pixel_polys: list[Any] = []
        pixel_values: list[float] = []
        for r in range(band_data.shape[0]):
            for c in range(band_data.shape[1]):
                value = accept_value(float(band_data[r, c]), params, nodata)
                if value is None:
                    continue
                pixel_polys.append(
                    pixel_box(
                        r,
                        c,
                        origin_x=origin_x,
                        origin_y=origin_y,
                        px_size_x=px_size_x,
                        px_size_y=px_size_y,
                    )
                )
                pixel_values.append(value)

        if not pixel_polys:
            return cells, observations, relationships

        pixel_tree = STRtree(pixel_polys)

        # ---- Step 3: per-cell area-weighted sum + emit -----
        for col, row, cell_metric in candidate_cells:
            # Project the cell into raster CRS for intersection
            # with raster pixels.
            cell_raster = sops.transform(metric_to_raster, cell_metric)
            if not region_in_raster.intersects(cell_raster):
                continue
            # Clip cell to region (we don't want to count area
            # outside the urban polygon).
            cell_clipped_raster = cell_raster.intersection(region_in_raster)
            if cell_clipped_raster.is_empty:
                continue
            candidate_idxs = pixel_tree.query(
                cell_clipped_raster, predicate="intersects"
            )
            if len(candidate_idxs) == 0:
                continue
            pop_sum = 0.0
            for ci in candidate_idxs:
                pix = pixel_polys[int(ci)]
                inter = pix.intersection(cell_clipped_raster)
                if inter.is_empty or pixel_area == 0:
                    continue
                pop_sum += pixel_values[int(ci)] * (inter.area / pixel_area)
            # Value thresholding (e.g. drop pop < 1) is no longer applied here —
            # it runs in the ingestion Filter phase over the built cells, so this
            # strategy emits the complete grid like the others.

            # Cell∩region fraction in the fishnet's working CRS
            # (params contract: every emitted cell carries it).
            inter_metric = cell_metric.intersection(region_metric)
            area_pct = (
                inter_metric.area / cell_metric.area if cell_metric.area > 0 else 0.0
            )
            # Build the storage-shape cell (geometry in EPSG:4326).
            cell_4326 = sops.transform(to_4326, cell_metric)
            # ``row``/``col`` are fishnet grid indices in the snapped
            # metric grid (stable for a given region+grid_size). They must
            # NOT be offset by the raster window's pixel offsets (a
            # different coordinate space) — doing so made the ref shift when
            # the source raster changed, breaking deterministic replay. The
            # pixel-grid path is the one that is legitimately raster-global.
            feature, observation, relationship = emit_cell(
                ctx,
                params,
                feature_type_id=feature_type_id,
                region_id=rel_region_id,
                record_ref=f"mr_{row}_{col}",
                cell_geom_4326=cell_4326,
                value=pop_sum,
                row=row,
                col=col,
                area_intersection_pct=area_pct,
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
            if cell_intersects_region(cell_4326, rel_region_polygon):
                relationships.append(relationship)
    return cells, observations, relationships
