"""Legacy-parity grid-construction strategies for ``RasterGridLoader``.

The two GHSCI v0 parity modes, split out of ``raster_grid.py`` so the modern
default path (``_raster_grid_core.iterate_pixels``) and the loader contract stay
free of the legacy machinery:

- ``emit_metric_regular_grid`` (``grid_method="metric_regular"``) — area-weighted
  population assignment onto a regular metric fishnet.
- ``emit_reprojected_pixel_grid`` (``grid_method="raster_pixels_in_target_crs"``)
  — reproject the raster into the target CRS, then vectorize pixels.

Both share the substrate in ``_raster_grid_core`` (``open_region_window`` /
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
    """Legacy-parity grid construction (metric_regular method).

    Build a regular ``grid_size_m × grid_size_m`` fishnet over the urban polygon
    in ``params.grid_crs``; for each cell, compute an **area-weighted** sum of
    raster pixels that intersect it; emit one ``grid_cell`` per fishnet cell + one
    observation carrying the area-weighted ``attribute_key`` value.

    Mirrors legacy GHSCI v0:

    1. ``_01_create_study_region.py`` builds the 100 m metric grid via
       ``ST_Buffer`` + grid generation in PostGIS.
    2. ``_05_compile_grid.py`` calls ``zonal_stats(grid_cells, raster,
       stats='sum')`` (which handles the area-weighting automatically via
       rasterstats' ``all_touched=False`` default).

    v2 replicates this without rasterstats by:

    - Building the fishnet as shapely boxes in ``params.grid_crs``
    - Reading the raster once over the bounded window
    - For each cell, intersecting with all overlapping pixel polygons in the
      raster's CRS; pop contribution = ``pixel_value × (intersection_area /
      pixel_area)``
    - Summing contributions per cell

    Architectural trade-off vs ``raster_pixels``: this method emits cells aligned
    to a stable metric grid rather than to the raster's native
    (Mollweide-distorted) pixel layout. The result is a tighter
    ``corr(cell_pop, cell_density)`` for downstream Family-2 density indicators
    (see parity report 2026-05-12 §3 / §6 for the trade-off rationale).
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

    # ---- Step 1: build the fishnet in params.grid_crs --------
    to_metric = pyproj.Transformer.from_crs(
        "EPSG:4326", params.grid_crs, always_xy=True
    ).transform
    to_4326 = pyproj.Transformer.from_crs(
        params.grid_crs, "EPSG:4326", always_xy=True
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
            params.grid_crs, src.crs, always_xy=True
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
            if (
                params.min_value_threshold is not None
                and pop_sum < params.min_value_threshold
            ):
                continue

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
                    "grid_crs": params.grid_crs,
                },
            )
            cells.append(feature)
            observations.append(observation)
            if cell_intersects_region(cell_4326, rel_region_polygon):
                relationships.append(relationship)
    return cells, observations, relationships


def emit_reprojected_pixel_grid(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    region_polygon_4326: Any,
    feature_type_id: FeatureTypeId,
    region_id: FeatureId,
    *,
    relationship_region_polygon_4326: Any | None = None,
    relationship_region_id: FeatureId | None = None,
) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
    """True legacy GHSCI v0 grid construction (raster_pixels_in_target_crs).

    Reproject the raster to ``params.grid_crs`` via ``rasterio.warp.reproject``
    (nearest-neighbor) BEFORE vectorizing pixels. The reprojected pixels become
    grid_cells. Mirrors legacy ``_04_create_population_grid.py``:

    - ``gdal.Translate(projWin=bbox)`` clips to buffered region bbox
    - ``reproject_raster`` to project metric CRS
    - ``raster2pgsql -t 1x1`` vectorizes one PostGIS cell per pixel
    - ``ST_ConvexHull(rast)`` stamps the pixel polygon

    Differs from ``raster_pixels`` (which vectorises in the raster's native CRS
    then reprojects geometry to EPSG:4326) and from ``metric_regular`` (which
    builds a synthetic fishnet). This is the closest possible match to legacy's
    grid origin and tessellation, because the cell positions are determined by
    ``rasterio``'s reprojection grid — same primitive ``gdal warp`` legacy uses.
    """
    import numpy as np
    import pyproj
    import rasterio
    import shapely.ops as sops
    from rasterio.warp import (
        Resampling,
        calculate_default_transform,
        reproject,
    )
    from rasterio.windows import bounds as window_bounds

    cells: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []
    rel_region_polygon = relationship_region_polygon_4326 or region_polygon_4326
    rel_region_id = relationship_region_id or region_id

    target_crs = params.grid_crs
    with rasterio.open(params.source_path) as src:
        band_data, window, src_window_transform, nodata, _region_in_src = (
            open_region_window(src, params, region_polygon_4326)
        )
        src_data = band_data.astype(np.float64)
        if src_data.size == 0:
            return cells, observations, relationships
        win_left, win_bottom, win_right, win_top = window_bounds(window, src.transform)

        # Destination grid in target_crs. ``calculate_default_transform``
        # derives the destination dimensions + transform correctly across
        # CRS units (the old code reused the source-CRS pixel size as the
        # target-CRS resolution, which exploded the array to millions of
        # columns when the source was geographic and the target metric).
        dst_transform, n_cols_t, n_rows_t = calculate_default_transform(
            src.crs,
            target_crs,
            src_data.shape[1],
            src_data.shape[0],
            left=win_left,
            bottom=win_bottom,
            right=win_right,
            top=win_top,
        )
        to_target = pyproj.Transformer.from_crs(
            "EPSG:4326", target_crs, always_xy=True
        ).transform
        region_target = sops.transform(to_target, region_polygon_4326)

        dst_array = np.full(
            (n_rows_t, n_cols_t),
            fill_value=(nodata if nodata is not None else np.nan),
            dtype=np.float64,
        )
        resampling_alg = getattr(Resampling, params.resampling_method)
        reproject(
            source=src_data,
            destination=dst_array,
            src_transform=src_window_transform,
            src_crs=src.crs,
            dst_transform=dst_transform,
            dst_crs=target_crs,
            resampling=resampling_alg,
            src_nodata=nodata,
            dst_nodata=nodata,
        )

        to_4326 = pyproj.Transformer.from_crs(
            target_crs, "EPSG:4326", always_xy=True
        ).transform

        px_size_x = abs(dst_transform.a)
        px_size_y = abs(dst_transform.e)
        origin_x = dst_transform.c
        origin_y = dst_transform.f
        for r in range(dst_array.shape[0]):
            for c in range(dst_array.shape[1]):
                value = accept_value(float(dst_array[r, c]), params, nodata)
                if value is None:
                    continue
                pixel_target = pixel_box(
                    r,
                    c,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    px_size_x=px_size_x,
                    px_size_y=px_size_y,
                )
                # Region clip in the target CRS. ``area_pct`` is the
                # pixel∩region fraction in the mode's working CRS
                # (params contract: every emitted cell carries it).
                if params.pixel_inclusion == "centroid":
                    if not region_target.contains(pixel_target.centroid):
                        continue
                    area_pct = 1.0
                else:
                    inter = pixel_target.intersection(region_target)
                    if inter.is_empty:
                        continue
                    area_pct = (
                        inter.area / pixel_target.area if pixel_target.area > 0 else 0.0
                    )
                # Build storage-shape geometry in EPSG:4326.
                pixel_4326 = sops.transform(to_4326, pixel_target)
                feature, observation, relationship = emit_cell(
                    ctx,
                    params,
                    feature_type_id=feature_type_id,
                    region_id=rel_region_id,
                    record_ref=f"rt_{r}_{c}",
                    cell_geom_4326=pixel_4326,
                    value=value,
                    row=r,
                    col=c,
                    area_intersection_pct=area_pct,
                    extra_attrs={
                        "grid_method": "raster_pixels_in_target_crs",
                        "grid_crs": target_crs,
                    },
                    lineage_extra={
                        "grid_method": "raster_pixels_in_target_crs",
                        "grid_crs": target_crs,
                    },
                )
                cells.append(feature)
                observations.append(observation)
                if cell_intersects_region(pixel_4326, rel_region_polygon):
                    relationships.append(relationship)
    return cells, observations, relationships


__all__ = ["emit_metric_regular_grid", "emit_reprojected_pixel_grid"]
