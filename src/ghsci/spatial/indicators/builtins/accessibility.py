"""
Accessibility to Essential Services - Composite Indicator

Computes accessibility scores by:
1. Creating a grid of evaluation points within the region
2. Computing Euclidean distances from each point to nearby POIs
3. Calculating composite scores from distance statistics (nearest, average, count)

Uses projected CRS for accurate distance calculations. Scores combine proximity
(50%), average distance (30%), and POI count (20%). Results are cached for performance.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Tuple

import geopandas as gpd
import numpy as np
from shapely import ops
from shapely.geometry import Point

from ghsci.api.models import DataType, ParameterSchema
from ghsci.spatial.indicators.context import IndicatorContext
from ghsci.spatial.indicators.registry import indicator
from ghsci.spatial.region.RegionFactory import RegionFactory
from ghsci.spatial.storage.backends import register_geodataframe_arrow
from ghsci.spatial.utils.pois import extract_pois

logger = logging.getLogger(__name__)

# Constants
DEFAULT_MAX_WALK_DISTANCE = 2000.0  # meters (~15 min walk)
MAX_GRID_POINTS = 1000  # Maximum evaluation points in grid
MAX_POI_COUNT_FOR_NORMALIZATION = 10.0  # Cap for POI count normalization

# Accessibility score weights (must sum to 1.0)
WEIGHT_NEAREST_DISTANCE = 0.5  # Proximity to nearest POI
WEIGHT_AVG_DISTANCE = 0.3  # Average distance to all POIs
WEIGHT_POI_COUNT = 0.2  # Number of nearby POIs


def _swap_poi_coordinates(pois_gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Swap lon/lat coordinates for POIs to match evaluation points.

    POIs from OSM may use (lat, lon) order while evaluation points use (lon, lat).
    This ensures consistent coordinate order for correct distance calculations.
    """

    def swap_xy_coords(geom):
        """Swap x and y coordinates."""
        if geom is None:
            return geom
        return ops.transform(
            lambda x, y, z=None: (y, x, z) if z is not None else (y, x), geom
        )

    logger.debug("Swapping lon/lat coordinates for POIs")
    pois_gdf = pois_gdf.copy()
    pois_gdf.geometry = pois_gdf.geometry.apply(swap_xy_coords)
    return pois_gdf


def _transform_to_projected_crs(
    pois_gdf: gpd.GeoDataFrame,
    eval_points: gpd.GeoDataFrame,
    original_crs: str,
) -> Tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, str]:
    """Transform to projected CRS for accurate distance calculations in meters.

    Geographic CRS (EPSG:4326) uses degrees, not meters. We transform to UTM
    (or Mollweide fallback) to compute accurate distances, then transform back.
    """
    is_geographic = "4326" in original_crs or "WGS84" in original_crs.upper()

    if not is_geographic:
        logger.info(f"Using existing projected CRS ({original_crs})")
        return pois_gdf, eval_points, original_crs

    # Try UTM first (most accurate for local regions)
    try:
        projected_crs = str(eval_points.estimate_utm_crs())
        logger.info(f"Transforming to UTM CRS ({projected_crs})")
        pois_gdf = pois_gdf.to_crs(projected_crs)
        eval_points = eval_points.to_crs(projected_crs)
        return pois_gdf, eval_points, projected_crs
    except Exception as e:
        # Fallback to Mollweide (good for global coverage)
        logger.warning(f"UTM estimation failed ({e}), using Mollweide (EPSG:54009)")
        projected_crs = "EPSG:54009"
        pois_gdf = pois_gdf.to_crs(projected_crs)
        eval_points = eval_points.to_crs(projected_crs)
        return pois_gdf, eval_points, projected_crs


def _extract_and_prepare_pois(
    region_cfg: Dict[str, Any],
    pois_config: Dict[str, Any],
) -> gpd.GeoDataFrame:
    """Extract POIs from configuration and prepare them for analysis.

    Args:
        region_cfg: Region configuration dictionary
        pois_config: POI configuration dictionary

    Returns:
        GeoDataFrame with POI points

    Raises:
        ValueError: If configuration is invalid or no POIs found
    """
    # Validate POI configuration
    if not isinstance(pois_config, dict):
        raise ValueError("Invalid 'pois' configuration; expected a dictionary.")

    pois_type = pois_config.get("type")
    if not pois_type:
        raise ValueError(
            "POIs configuration is missing 'type' field. Expected one of {'file', 'custom'}."
        )

    # Build region from configuration
    try:
        region = RegionFactory.from_settings(region_cfg, base_dir=None)
    except Exception as e:
        raise ValueError(f"Failed to construct region from configuration: {e}") from e

    logger.info(f"Region bounds: {region.bounds}")

    # Extract POIs based on type
    logger.info("Extracting POIs from OSM")
    if pois_type == "custom":
        tags = pois_config.get("tags")
        if not tags:
            raise ValueError(
                "POIs configuration type 'custom' requires a non-empty 'tags' dictionary."
            )
        pois_gdf = extract_pois(region=region, tags=tags, as_points=True)
    elif pois_type == "file":
        csv_path = pois_config.get("file")
        if not csv_path:
            raise ValueError(
                "POIs configuration type 'file' requires a non-empty 'file' path to a CSV."
            )
        pois_gdf = extract_pois(region=region, tags_file=csv_path, as_points=True)
    else:
        raise ValueError(f"Unsupported POIs configuration type: {pois_type!r}")

    if pois_gdf.empty:
        raise ValueError("POIs layer is empty - cannot compute accessibility")

    logger.info(f"Extracted {len(pois_gdf)} POIs (CRS: {pois_gdf.crs})")

    # Swap coordinates and transform to region CRS
    pois_gdf = _swap_poi_coordinates(pois_gdf)
    pois_gdf = pois_gdf.to_crs(region.crs)

    return pois_gdf


def _create_evaluation_grid(
    region, max_points: int = MAX_GRID_POINTS
) -> gpd.GeoDataFrame:
    """Create regular grid of evaluation points within region.

    Creates sqrt(max_points) × sqrt(max_points) grid, then clips to region geometry.
    """
    bounds = region.bounds
    x_min, y_min, x_max, y_max = bounds
    crs = region.crs

    if x_min >= x_max or y_min >= y_max:
        raise ValueError(f"Invalid region bounds: {bounds}")

    # Calculate grid resolution (e.g., 1000 points → ~32×32 grid)
    n_points_per_dim = int(np.sqrt(max_points))
    if n_points_per_dim < 2:
        n_points_per_dim = 2

    # Create evenly spaced coordinates
    x_coords = np.linspace(x_min, x_max, n_points_per_dim)
    y_coords = np.linspace(y_min, y_max, n_points_per_dim)

    # Generate grid points (Cartesian product)
    points = [Point(x, y) for x in x_coords for y in y_coords]
    gdf = gpd.GeoDataFrame({"geometry": points}, crs=crs)

    # Clip to region geometry (remove points outside actual region)
    gdf = gdf[gdf.geometry.within(region.geometry)].copy()

    logger.info(f"Created {len(gdf)} evaluation points")
    return gdf


def _register_data_in_duckdb(
    sess: Any,
    pois_gdf: gpd.GeoDataFrame,
    eval_points: gpd.GeoDataFrame,
) -> gpd.GeoDataFrame:
    """Register POIs and evaluation points in DuckDB for spatial queries.

    Args:
        sess: DuckDB session
        pois_gdf: POI GeoDataFrame
        eval_points: Evaluation points GeoDataFrame

    Returns:
        Evaluation points GeoDataFrame with point_id column
    """
    # Register POIs
    register_geodataframe_arrow(sess.raw, "pois_view", pois_gdf)
    sess.execute("DROP TABLE IF EXISTS pois")
    sess.execute("CREATE TEMP TABLE pois AS SELECT geometry FROM pois_view")

    # Register evaluation points with IDs
    eval_points_with_id = eval_points.copy().reset_index(drop=True)
    eval_points_with_id["point_id"] = eval_points_with_id.index.values

    register_geodataframe_arrow(sess.raw, "eval_points_view", eval_points_with_id)
    sess.execute("DROP TABLE IF EXISTS eval_points")
    sess.execute(
        "CREATE TEMP TABLE eval_points AS SELECT geometry, point_id FROM eval_points_view"
    )

    logger.info(
        f"Registered {len(eval_points_with_id)} evaluation points and {len(pois_gdf)} POIs in DuckDB"
    )

    return eval_points_with_id


def _compute_poi_distances(
    sess: Any,
    max_walk_distance: float,
    eval_points_crs: str,
) -> gpd.GeoDataFrame:
    """Compute distances from evaluation points to POIs using DuckDB.

    Uses 3-step query: (1) Filter pairs with ST_DWithin, (2) Compute exact distances,
    (3) Aggregate stats (min, avg, count) per evaluation point.
    """
    query = """
        WITH candidate_pairs AS (
            SELECT
                e.point_id,
                e.geometry AS eval_geom,
                p.geometry AS poi_geom
            FROM eval_points e
            CROSS JOIN pois p
            WHERE ST_DWithin(e.geometry, p.geometry, ?)
        ),
        distances AS (
            SELECT
                point_id,
                eval_geom,
                ST_Distance(eval_geom, poi_geom) AS distance_meters
            FROM candidate_pairs
        ),
        poi_stats AS (
            SELECT
                point_id,
                eval_geom,
                MIN(distance_meters) AS min_distance,
                AVG(distance_meters) AS avg_distance,
                COUNT(*) AS poi_count
            FROM distances
            GROUP BY point_id, eval_geom
        )
        SELECT * FROM poi_stats
    """

    try:
        result = sess.execute(query, [max_walk_distance]).fetchdf()
        logger.info(
            f"Computed distances for {len(result)} evaluation points with nearby POIs"
        )
        return result
    except Exception as e:
        logger.error(f"Failed to compute distances: {e}")
        raise RuntimeError(f"Distance computation failed: {e}") from e


def _calculate_accessibility_scores(
    distances_df: gpd.GeoDataFrame,
    max_walk_distance: float,
) -> gpd.GeoDataFrame:
    """Calculate composite accessibility scores from distance statistics.

    Formula: score = 0.5×min_score + 0.3×avg_score + 0.2×count_score
    - min_score = (max_distance - min_distance) / max_distance
    - avg_score = (max_distance - avg_distance) / max_distance
    - count_score = min(poi_count / 10, 1.0)

    Returns score 0-1 where 1 = best accessibility.
    """
    # Normalize each component to 0-1 range
    min_distance_score = (
        (max_walk_distance - distances_df["min_distance"]) / max_walk_distance
    ).clip(lower=0.0, upper=1.0)

    avg_distance_score = (
        (max_walk_distance - distances_df["avg_distance"]) / max_walk_distance
    ).clip(lower=0.0, upper=1.0)

    poi_count_score = (
        distances_df["poi_count"] / MAX_POI_COUNT_FOR_NORMALIZATION
    ).clip(lower=0.0, upper=1.0)

    # Weighted combination
    distances_df["accessibility_score"] = (
        WEIGHT_NEAREST_DISTANCE * min_distance_score
        + WEIGHT_AVG_DISTANCE * avg_distance_score
        + WEIGHT_POI_COUNT * poi_count_score
    ).clip(lower=0.0, upper=1.0)

    return distances_df


def _create_empty_result(crs: str) -> gpd.GeoDataFrame:
    """Create empty GeoDataFrame with correct structure.

    Args:
        crs: Coordinate reference system

    Returns:
        Empty GeoDataFrame with required columns
    """
    return gpd.GeoDataFrame(
        {
            "point_id": [],
            "min_distance": [],
            "avg_distance": [],
            "poi_count": [],
            "accessibility_score": [],
        },
        geometry=[],
        crs=crs,
    )


@indicator(
    id="accessibility_to_essential_services",
    name="Accessibility to Essential Services",
    description=(
        "Composite walkability indicator evaluating Euclidean distance-based accessibility "
        "from grid-based evaluation points to essential services (POIs). "
        "Considers proximity to nearest POI, average distance to all POIs, and number of nearby POIs."
    ),
    input_layers={},
    parameters={
        "max_walk_distance": ParameterSchema(
            type="number",
            title="Maximum Walk Distance (meters)",
            description="Maximum distance to consider for accessibility (default: 2000m)",
            required=False,
            default=DEFAULT_MAX_WALK_DISTANCE,
        ),
    },
    category="Accessibility",
    tags=[
        "accessibility",
        "walkability",
        "services",
        "composite",
        "grid-based",
        "duckdb",
    ],
    output_type=DataType.VECTOR,
    output_format="parquet",
)
def compute_accessibility_to_essential_services(
    layers: Dict[str, Any],
    ctx: IndicatorContext,
    max_walk_distance: float = DEFAULT_MAX_WALK_DISTANCE,
    **kwargs,
) -> gpd.GeoDataFrame:
    """Compute accessibility to essential services using Euclidean distances.

    Process: (1) Extract POIs, (2) Create evaluation grid, (3) Transform to projected CRS,
    (4) Compute distances in DuckDB, (5) Calculate composite scores, (6) Transform back.

    Returns GeoDataFrame with columns: point_id, min_distance, avg_distance, poi_count,
    accessibility_score (0-1), and geometry.
    """
    # Validate parameters
    if max_walk_distance <= 0:
        raise ValueError(
            f"max_walk_distance must be positive, got: {max_walk_distance}"
        )

    if ctx.cache is None:
        raise ValueError(
            "Context missing cache manager - cannot use intermediate artifacts"
        )

    # Extract configuration
    user_config = ctx.run_context.get("user_config", {}) or {}
    pois_config = user_config.get("pois") or {}
    region_cfg = user_config.get("region") or {}

    if not region_cfg:
        raise ValueError("Missing required 'region' configuration in user_config")

    # Step 1: Extract and prepare POIs
    pois_gdf = _extract_and_prepare_pois(region_cfg, pois_config)

    # Step 2: Create evaluation grid
    region = RegionFactory.from_settings(region_cfg, base_dir=None)
    eval_points = _create_evaluation_grid(region, MAX_GRID_POINTS)
    original_crs = str(region.crs)

    # Step 3: Transform to projected CRS for accurate distance calculations
    pois_gdf, eval_points, distance_crs = _transform_to_projected_crs(
        pois_gdf, eval_points, original_crs
    )

    # Step 4: Register data in DuckDB
    sess = ctx.duckdb.job
    eval_points_with_id = _register_data_in_duckdb(sess, pois_gdf, eval_points)

    # Step 5: Compute distances (cached)
    def _compute_distances():
        """Compute distances - wrapped for caching."""
        distances_df = _compute_poi_distances(sess, max_walk_distance, eval_points.crs)

        if distances_df.empty:
            logger.warning("No POIs found within maximum walk distance")
            return _create_empty_result(eval_points.crs)

        distances_df = _calculate_accessibility_scores(distances_df, max_walk_distance)

        # Merge with evaluation points (left join to keep all points)
        distances_df["point_id"] = distances_df["point_id"].astype(int)
        eval_points_with_id["point_id"] = eval_points_with_id["point_id"].astype(int)

        result_gdf = eval_points_with_id.merge(
            distances_df[
                [
                    "point_id",
                    "min_distance",
                    "avg_distance",
                    "poi_count",
                    "accessibility_score",
                ]
            ],
            on="point_id",
            how="left",
        )

        # Fill NaN for points with no POIs within range
        result_gdf["min_distance"] = result_gdf["min_distance"].fillna(float("inf"))
        result_gdf["avg_distance"] = result_gdf["avg_distance"].fillna(float("inf"))
        result_gdf["poi_count"] = result_gdf["poi_count"].fillna(0)
        result_gdf["accessibility_score"] = result_gdf["accessibility_score"].fillna(
            0.0
        )

        return gpd.GeoDataFrame(result_gdf, geometry="geometry", crs=eval_points.crs)

    # Build cache key (grid size, bounds hash, CRS)
    eval_points_key = f"grid_{len(eval_points)}_{eval_points.total_bounds.tobytes().hex()[:16]}_{distance_crs}"

    distance_handle = ctx.cache.get_or_compute(
        name="network_distances",
        inputs={"eval_points_key": eval_points_key},
        params={"max_walk_distance": max_walk_distance},
        compute=_compute_distances,
        materialize_as="geoparquet",
    )

    distance_results = distance_handle.as_geodataframe()

    # Step 6: Transform results back to original CRS if needed
    is_geographic = "4326" in original_crs or "WGS84" in original_crs.upper()
    if is_geographic and str(distance_results.crs) != original_crs:
        logger.info(f"Transforming results back to original CRS ({original_crs})")
        distance_results = distance_results.to_crs(original_crs)

    logger.info(f"Computed accessibility for {len(distance_results)} evaluation points")
    return distance_results
