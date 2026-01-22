"""Sample points dataset loading for indicator execution.

This module is intentionally distinct from `ghsci.spatial.utils.sample_points`,
which generates sample points along network edges.

Here, `sample_points` refers to an optional *input* dataset of point geometries
(file-based) that can be injected into indicator execution context.

Design constraints:
- File paths are resolved/validated at config-load time and snapshotted into runs.context.
- Job execution should not depend on global active-project state.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

import geopandas as gpd

logger = logging.getLogger(__name__)

DEFAULT_CUSTOM_CRS = "EPSG:4326"

# Tolerance for deduplicating sample points (in meters).
# Points within this distance are considered duplicates and merged.
# 5cm (0.05m) is sufficient for GPS-level precision while avoiding
# floating-point artifacts from coordinate transformations.
DEFAULT_DEDUP_TOLERANCE_M = 0.05


def generate_custom_sample_points(
    spec: Mapping[str, Any], run_context: Mapping[str, Any] | None = None
) -> gpd.GeoDataFrame:
    """Placeholder custom generator.

    In the future this can use region + OSM data to generate points. For now it returns an
    empty GeoDataFrame.
    """

    method = spec.get("method", "uniform_in_region")

    if method == "along_network":
        return _generate_sample_points_along_network(spec, run_context)
    elif method == "uniform_in_region":
        return _generate_sample_points_uniform_in_region(spec, run_context)
    else:
        raise ValueError(f"Unsupported sample points method: {method!r}")


def _generate_sample_points_along_network(
    spec: Mapping[str, Any], run_context: Mapping[str, Any] | None = None
) -> gpd.GeoDataFrame:
    """Generate sample points along walking network edges.

    Uses the existing LayerLoaderFactory and registered osmnx service loader.

    Args:
        spec: Sample points configuration spec
        run_context: Run context containing user_config

    Returns:
        GeoDataFrame with sample points along network edges
    """
    if run_context is None:
        raise ValueError(
            "method='along_network' requires run_context to load network configuration"
        )

    from ghsci.api.models import DataType, LayerSource, LayerSourceType, LayerSpec
    from ghsci.spatial.indicators.loaders import LayerLoaderFactory
    from ghsci.spatial.region.RegionFactory import RegionFactory

    user_config = run_context.get("user_config", {})
    network_config = user_config.get("network", {})
    region_config = user_config.get("region", {})
    # Handle both dict and Pydantic model cases
    sampling_interval = (
        getattr(spec, "sampling_interval", None)
        if not isinstance(spec, Mapping)
        else spec.get("sampling_interval", None)
    ) or 100
    region_obj = RegionFactory.from_settings(region_config, base_dir=None)

    # Build LayerSource - the registered osmnx service loader handles everything
    network_source = LayerSource(
        source_type=LayerSourceType.SERVICE,
        service_url=network_config.get("service_url", "osmnx"),
        query={
            "network_type": network_config.get("network_type", "walk"),
            "region": region_obj,
        },
    )

    # Load network using LayerLoaderFactory (automatically uses registered osmnx loader)
    loader_factory = LayerLoaderFactory(run_context=run_context)
    network_spec = LayerSpec(
        name="network",
        data_type=DataType.NETWORK,
        crs="EPSG:4326",
    )

    network_handle = loader_factory.load_layer(network_spec, network_source)
    network_graph = network_handle.as_object()

    import osmnx as ox

    edges_gdf = ox.graph_to_gdfs(network_graph, nodes=False, edges=True)
    if edges_gdf.empty:
        raise ValueError("No edges found in network")

    if edges_gdf.crs is None:
        edges_gdf.set_crs("EPSG:4326", inplace=True)

    return _generate_sample_points_along_network_edges(edges_gdf, sampling_interval)


def _dedup_points_metric(
    pts_m: gpd.GeoDataFrame,
    tol_m: float = DEFAULT_DEDUP_TOLERANCE_M,
    aggregate_edges: bool = False,
    *,
    snap_geometry: bool = True,
) -> gpd.GeoDataFrame:
    """Deduplicate points within a metric tolerance.

    Args:
        pts_m: GeoDataFrame with Point geometries in a metric (meter-based) CRS.
        tol_m: Tolerance in meters for considering points as duplicates.
            Points within this distance are merged. Default is 5cm (0.05m).
        aggregate_edges: If True, collect all edge_index values for merged points.
        snap_geometry: If True, snap output coordinates to the tolerance grid
            for stable/reproducible coordinates.

    Returns:
        Deduplicated GeoDataFrame.
    """
    import numpy as np
    import shapely

    if pts_m.empty:
        return pts_m

    geoms = pts_m.geometry.to_numpy()
    coords = shapely.get_coordinates(geoms)  # (n,2) for Points

    if tol_m <= 0:
        # exact dedupe (fast enough), no tolerance
        keys = shapely.to_wkb(geoms)
    else:
        qx = np.rint(coords[:, 0] / tol_m).astype(np.int64)
        qy = np.rint(coords[:, 1] / tol_m).astype(np.int64)
        keys = np.empty(len(qx), dtype=[("x", np.int64), ("y", np.int64)])
        keys["x"] = qx
        keys["y"] = qy

    if not aggregate_edges:
        _, idx = np.unique(keys, return_index=True)
        idx.sort()  # keep first-occurrence order
        out = pts_m.iloc[idx].copy()
        if tol_m > 0 and snap_geometry:
            out.geometry = shapely.points(qx[idx] * tol_m, qy[idx] * tol_m)
        return out

    # aggregate_edges=True (slower path; usually fewer points after dedupe anyway)
    import pandas as pd

    _, inv = np.unique(keys, return_inverse=True)
    order = np.argsort(inv, kind="mergesort")
    inv_s = inv[order]
    edge_s = pts_m["edge_index"].to_numpy()[order]

    starts = np.flatnonzero(np.r_[True, inv_s[1:] != inv_s[:-1]])
    ends = np.r_[starts[1:], len(order)]

    first_rows = order[starts]
    if tol_m > 0 and snap_geometry:
        geom_out = shapely.points(qx[first_rows] * tol_m, qy[first_rows] * tol_m)
    else:
        geom_out = geoms[first_rows]

    edge_lists = [list(pd.unique(edge_s[s:e])) for s, e in zip(starts, ends)]

    return gpd.GeoDataFrame(
        {"geometry": geom_out, "edge_index": edge_lists},
        geometry="geometry",
        crs=pts_m.crs,
    )


def _generate_sample_points_along_network_edges(
    edges_gdf: gpd.GeoDataFrame,
    sampling_interval_m: float,
    *,
    include_start: bool = True,
    include_end: bool = True,
    start_offset_m: float = 0.0,
    sort_within_edge: bool = False,
) -> gpd.GeoDataFrame:
    """
    Generate sample points along network edges every `sampling_interval_m` meters.

    - If CRS is not meter-based, reprojects to a metric CRS chosen by
      GeoPandas estimate_utm_crs(), samples, then reprojects back.
    - Uses Shapely 2.x vectorized interpolation for performance.

    Returns:
        GeoDataFrame with Point geometries and column:
          - edge_index: original edge index from `edges_gdf.index`
    """
    import numpy as np
    import shapely
    from pyproj import CRS

    # ---- validation ----
    if edges_gdf.empty:
        logger.warning("Empty edges GeoDataFrame provided")
        return gpd.GeoDataFrame(
            {"geometry": []},
            geometry="geometry",
            crs=edges_gdf.crs or DEFAULT_CUSTOM_CRS,
        )

    if sampling_interval_m <= 0:
        raise ValueError(
            f"sampling_interval_m must be positive, got {sampling_interval_m}"
        )

    if start_offset_m < 0:
        raise ValueError(f"start_offset_m must be >= 0, got {start_offset_m}")

    if edges_gdf.crs is None:
        logger.warning(
            "Edges have no CRS; defaulting to DEFAULT_CUSTOM_CRS. "
            "Meter-based sampling may be wrong if this CRS is incorrect."
        )
        edges_gdf = edges_gdf.set_crs(DEFAULT_CUSTOM_CRS, inplace=False)

    orig_crs = edges_gdf.crs
    orig_crs_obj = CRS.from_user_input(orig_crs)

    # ---- filter + explode to LineString ----
    g = edges_gdf.geometry
    valid = (
        g.notna() & (~g.is_empty) & g.geom_type.isin(["LineString", "MultiLineString"])
    )
    if not valid.any():
        logger.warning("No valid LineString/MultiLineString geometries found")
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=orig_crs)

    edges = edges_gdf.loc[valid, ["geometry"]].copy()
    edges[
        "edge_index"
    ] = edges.index.to_numpy()  # stable id, survives explode/reproject

    try:
        edges = edges.explode(index_parts=False)
    except TypeError:
        edges = edges.explode()

    edges = edges[edges.geometry.geom_type == "LineString"]
    if edges.empty:
        logger.warning("No LineString geometries after explode")
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=orig_crs)

    # ---- helpers ----
    def _is_meter_projected(crs_obj: CRS) -> bool:
        if not crs_obj.is_projected:
            return False
        try:
            unit = (crs_obj.axis_info[0].unit_name or "").lower()
            return unit in {"metre", "meter", "metres", "meters", "m"}
        except Exception:
            return False

    def _sample_metric(df_m: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        """df_m must be in meters CRS and have columns: geometry (LineString), edge_index."""
        geoms = df_m.geometry.to_numpy()
        edge_ids = df_m["edge_index"].to_numpy()

        L = df_m.geometry.length.to_numpy()
        nz = L > 0
        if not nz.any():
            return gpd.GeoDataFrame(
                {"geometry": [], "edge_index": []}, geometry="geometry", crs=df_m.crs
            )

        geoms, edge_ids, L = geoms[nz], edge_ids[nz], L[nz]

        interval = float(sampling_interval_m)
        eps = 1e-9

        # Regular sampling start
        if include_start:
            base_start = np.full_like(L, float(start_offset_m), dtype=float)
        else:
            base_start = np.full_like(
                L,
                float(start_offset_m) if start_offset_m > 0 else interval,
                dtype=float,
            )

        # number of regular points per edge
        n = np.floor((L - base_start + eps) / interval).astype(int) + 1
        n = np.maximum(n, 0)

        total = int(n.sum())
        e = np.repeat(np.arange(len(geoms), dtype=int), n)

        starts = np.cumsum(n) - n
        k = np.arange(total, dtype=float) - np.repeat(starts, n)
        d = base_start[e] + k * interval

        # Optional explicit 0 when include_start and start_offset>0
        if include_start and start_offset_m > 0:
            e0 = np.arange(len(geoms), dtype=int)
            d0 = np.zeros(len(geoms), dtype=float)
            e = np.concatenate([e0, e])
            d = np.concatenate([d0, d])

        # Optional endpoint
        if include_end:
            last = np.where(n > 0, base_start + (n - 1) * interval, -np.inf)
            need_end = (L > 0) & ((n == 0) | (L - last > (interval * 1e-6 + eps)))
            ee = np.where(need_end)[0].astype(int)
            if ee.size:
                e = np.concatenate([e, ee])
                d = np.concatenate([d, L[ee].astype(float)])

        if e.size == 0:
            return gpd.GeoDataFrame(
                {"geometry": [], "edge_index": []}, geometry="geometry", crs=df_m.crs
            )

        if sort_within_edge:
            o = np.lexsort((d, e))
            e, d = e[o], d[o]

        pts = shapely.line_interpolate_point(geoms[e], d)  # Shapely 2.0 vectorized
        return gpd.GeoDataFrame(
            {"geometry": pts, "edge_index": edge_ids[e]},
            geometry="geometry",
            crs=df_m.crs,
        )

    # ---- sampling path ----
    if _is_meter_projected(orig_crs_obj):
        out = _sample_metric(edges)
        out = out.set_crs(orig_crs, inplace=False)
        return out

    edges_wgs = edges.to_crs(4326)
    metric_crs = edges_wgs.estimate_utm_crs()

    if metric_crs is None:
        # This block fixes your IndentationError risk: it is a real, indented block.
        raise ValueError(
            "estimate_utm_crs() returned None; cannot choose a metric CRS automatically"
        )

    edges_m = edges.to_crs(metric_crs)
    pts_m = _sample_metric(edges_m)
    pts_m = _dedup_points_metric(pts_m, aggregate_edges=False)
    pts = pts_m.to_crs(orig_crs)

    logger.info(f"Generated {len(pts)} sample points along {len(edges)} edges")
    return pts


def _generate_sample_points_uniform_in_region(
    spec: Mapping[str, Any], run_context: Mapping[str, Any] | None = None
) -> gpd.GeoDataFrame:
    """Generate sample points uniformly within a region boundary.

    Note: This is currently a stub implementation that returns an empty GeoDataFrame.
    """
    return gpd.GeoDataFrame(
        {"geometry": []}, geometry="geometry", crs=DEFAULT_CUSTOM_CRS
    )


def load_sample_points(
    spec: Mapping[str, Any] | Any,
    run_context: Mapping[str, Any] | None = None,
) -> gpd.GeoDataFrame:
    """Load sample points from a file spec, or generate them for `type=custom`.

    Args:
        spec: Either a dict-like spec (from runs.context user_config) or a Pydantic model.
        run_context: Optional run context for custom generation methods that need additional data.

    Returns:
        GeoDataFrame containing point geometries.

    Raises:
        ValueError: if the file cannot be read or does not contain point geometries.
    """

    # Support both dict-like and Pydantic model objects.
    spec_type = getattr(spec, "type", None) or (
        spec.get("type") if isinstance(spec, Mapping) else None
    )

    if spec_type == "custom":
        spec_dict = spec if isinstance(spec, Mapping) else spec.model_dump()
        return generate_custom_sample_points(spec_dict, run_context=run_context)

    if spec_type != "file":
        raise ValueError(f"Invalid sample_points spec type: {spec_type!r}")

    file_val = getattr(spec, "file", None) or (
        spec.get("file") if isinstance(spec, Mapping) else None
    )
    if not isinstance(file_val, str) or not file_val.strip():
        raise ValueError("sample_points.type=file requires a non-empty 'file'")

    layer: str | None = (
        getattr(spec, "layer", None)
        if not isinstance(spec, Mapping)
        else spec.get("layer")
    )
    query: str | None = (
        getattr(spec, "query", None)
        if not isinstance(spec, Mapping)
        else spec.get("query")
    )

    path = Path(file_val)
    if not path.exists():
        raise ValueError(f"sample_points file does not exist: {path}")

    suffix = path.suffix.lower()
    try:
        if suffix == ".parquet":
            gdf = gpd.read_parquet(path)
        else:
            # geopandas can read .gpkg and GeoJSON via fiona
            gdf = gpd.read_file(path, layer=layer)
    except Exception as e:
        raise ValueError(f"Failed to read sample_points file {path}: {e}") from e

    if gdf is None or gdf.empty:
        # Preserve CRS if available.
        crs = gdf.crs if gdf is not None else None
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs)

    if gdf.geometry is None:
        raise ValueError("sample_points dataset has no geometry column")

    # Apply optional attribute filter.
    if isinstance(query, str) and query.strip():
        try:
            gdf = gdf.query(query)
        except Exception as e:
            raise ValueError(f"Invalid sample_points.query {query!r}: {e}") from e

    if gdf.empty:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=gdf.crs)

    # Normalize to point geometries.
    geom_types = set(gdf.geometry.geom_type.dropna().unique().tolist())
    if "MultiPoint" in geom_types:
        try:
            gdf = gdf.explode(index_parts=False)
        except TypeError:
            # geopandas<0.12 compatibility
            gdf = gdf.explode()

    # Validate that remaining geometries are points.
    valid_mask = (
        gdf.geometry.notna()
        & (~gdf.geometry.is_empty)
        & (gdf.geometry.geom_type == "Point")
    )
    gdf = gdf.loc[valid_mask].copy()

    if gdf.empty:
        raise ValueError("sample_points dataset contains no valid Point geometries")

    # If CRS is missing (common in some GeoJSON workflows), default to EPSG:4326.
    if gdf.crs is None:
        logger.warning(
            "sample_points dataset has no CRS; defaulting to EPSG:4326 (GeoJSON default)"
        )
        gdf = gdf.set_crs(DEFAULT_CUSTOM_CRS)

    return gdf
