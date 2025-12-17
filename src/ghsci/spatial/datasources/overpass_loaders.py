"""
Overpass API-based loaders for OSM features.

This module provides:
- load_overpass_features: Load OSM features via Overpass API

Error semantics:
- When bounds are provided, a CRS is required and enforced via normalize_geometry_input.
  Calls with bounds and missing CRS raise ValueError("CRS parameter is required when using bounds").
"""

import logging
import time
from typing import Any, Dict, Optional, Tuple, Union

import geopandas as gpd

from ghsci.cache import build_key
from ghsci.cache.codecs import GeoParquetCodec
from ghsci.cache.unified import get_namespace_cache
from ghsci.spatial.layers.metadata import attach_layer_metadata
from ghsci.spatial.utils.geometry import normalize_boundary_to_wgs84

from . import loaders as _loaders


def _get_overpy():
    """Lazy import of overpy."""
    try:
        import overpy

        return overpy
    except ImportError:
        raise ImportError(
            "overpy is required for Overpass API loading. Install with: pip install overpy"
        )


def _escape_overpass_string(s: str) -> str:
    """Escape special characters for Overpass QL strings.

    Args:
        s: String to escape

    Returns:
        Escaped string safe for use in Overpass QL queries
    """
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _build_overpass_query(
    boundary: Any,
    tags: Dict[str, Union[str, bool]],
    element_type: str = "nwr",
    timeout: int = 180,
) -> str:
    """Build Overpass QL query from boundary and tags.

    Args:
        boundary: Normalized boundary object with bounds_wgs84
        tags: Dictionary of OSM tags to filter
        element_type: OSM element type ("node", "way", "relation", or "nwr" for all)
        timeout: Query timeout in seconds

    Returns:
        Overpass QL query string
    """
    left, bottom, right, top = boundary.bounds_wgs84

    # Build tag filter
    tag_filters = []
    for key, value in tags.items():
        # Escape keys/values for Overpass QL
        escaped_key = _escape_overpass_string(str(key))
        if isinstance(value, bool):
            if value:
                tag_filters.append(f'["{escaped_key}"]')
            else:
                # Overpass QL tag absence syntax is [!"key"]
                tag_filters.append(f'[!"{escaped_key}"]')
        else:
            escaped_value = _escape_overpass_string(str(value))
            tag_filters.append(f'["{escaped_key}"="{escaped_value}"]')

    tag_filter = "".join(tag_filters)

    # Build Overpass QL query
    # Using bbox query format: (south,west,north,east)
    query = f"""
[out:json][timeout:{timeout}];
(
  {element_type}{tag_filter}({bottom},{left},{top},{right});
);
out geom;
"""
    return query.strip()


def _build_multipolygon_from_relation(
    relation: Any, way_lookup: Dict[int, Any], logger: logging.Logger
) -> Any:
    """Build MultiPolygon geometry from an OSM relation.

    Args:
        relation: Overpy Relation object
        way_lookup: Dictionary mapping way IDs to their geometries
        logger: Logger instance for warnings/debug messages

    Returns:
        MultiPolygon geometry, or None if geometry cannot be built
    """
    from shapely.geometry import MultiPolygon
    from shapely.geometry import Polygon as ShapelyPolygon

    # Use OverPy types to detect relation way members
    overpy = _get_overpy()

    try:
        # Group members by role
        outer_ways = []
        inner_ways = []

        for member in relation.members:
            # OverPy exposes specific classes for relation members; there is no `type` attribute
            if not isinstance(member, overpy.RelationWay):
                continue

            way_id = member.ref
            if way_id not in way_lookup:
                # Member way not in result - can't build complete geometry
                logger.debug(
                    f"Member way {way_id} of relation {relation.id} not found in result"
                )
                continue

            way_geom = way_lookup[way_id]
            role = member.role.lower() if member.role else ""

            if role == "outer":
                outer_ways.append(way_geom)
            elif role == "inner":
                inner_ways.append(way_geom)

        if not outer_ways:
            # No outer ways found - can't build geometry
            return None

        # Build polygons from outer ways
        polygons = []
        for outer_geom in outer_ways:
            if isinstance(outer_geom, ShapelyPolygon):
                polygons.append(outer_geom)
            elif hasattr(outer_geom, "coords"):
                # LineString - try to make it a polygon if closed
                coords = list(outer_geom.coords)
                if len(coords) >= 4 and coords[0] == coords[-1]:
                    try:
                        polygons.append(ShapelyPolygon(coords))
                    except Exception as e:
                        logger.debug(f"Could not create polygon from outer way: {e}")
                        continue

        if not polygons:
            return None

        # Handle inner ways (holes)
        if inner_ways:
            # For simplicity, try to assign inner rings to outer polygons
            # This is a simplified approach - full multipolygon handling would require
            # spatial analysis to determine which inner ring belongs to which outer ring
            for inner_geom in inner_ways:
                if isinstance(inner_geom, ShapelyPolygon):
                    # Try to add as hole to the first polygon that contains it
                    for i, poly in enumerate(polygons):
                        if poly.contains(inner_geom.exterior):
                            try:
                                polygons[i] = ShapelyPolygon(
                                    poly.exterior, [inner_geom.exterior]
                                )
                                break
                            except Exception:
                                # If adding hole fails, skip this inner ring
                                logger.debug(
                                    f"Could not add inner ring to polygon in relation {relation.id}"
                                )
                                break
                elif hasattr(inner_geom, "coords"):
                    coords = list(inner_geom.coords)
                    if len(coords) >= 4 and coords[0] == coords[-1]:
                        try:
                            inner_poly = ShapelyPolygon(coords)
                            # Try to add as hole
                            for i, poly in enumerate(polygons):
                                if poly.contains(inner_poly.exterior):
                                    try:
                                        polygons[i] = ShapelyPolygon(
                                            poly.exterior, [inner_poly.exterior]
                                        )
                                        break
                                    except Exception:
                                        break
                        except Exception:
                            continue

        # Return MultiPolygon (or single Polygon if only one)
        if len(polygons) == 1:
            return polygons[0]
        else:
            try:
                return MultiPolygon(polygons)
            except Exception as e:
                logger.debug(
                    f"Could not create MultiPolygon: {e}, returning first polygon"
                )
                return polygons[0] if polygons else None

    except Exception as e:
        logger.warning(
            f"Error building multipolygon from relation {relation.id}: {e}",
            exc_info=True,
        )
        return None


def _overpass_result_to_geodataframe(
    result: Any,
    tags: Dict[str, Union[str, bool]],
) -> gpd.GeoDataFrame:
    """Convert Overpass API result to GeoDataFrame.

    Args:
        result: Overpy Result object
        tags: Original tags used for query (for future validation/metadata; currently unused)

    Returns:
        GeoDataFrame with features
    """
    from shapely.geometry import LineString, MultiPolygon, Point
    from shapely.geometry import Polygon as ShapelyPolygon

    logger = logging.getLogger(__name__)
    features = []

    # Process nodes
    for node in result.nodes:
        geom = Point(node.lon, node.lat)
        attrs = {"osmid": node.id, "element_type": "node"}
        # Add all tags
        for key, value in node.tags.items():
            attrs[key] = value
        features.append({"geometry": geom, **attrs})

    # Process ways and build lookup for relation processing
    way_lookup = {}
    for way in result.ways:
        coords = None

        # Prefer geometry list from Overpass `out geom` to avoid node resolution
        geom_points = getattr(way, "geometry", None)
        if geom_points:
            try:
                coords = [(p.lon, p.lat) for p in geom_points]  # type: ignore[attr-defined]
            except Exception:
                # Fallback if geometry points are dict-like
                try:
                    coords = [(p["lon"], p["lat"]) for p in geom_points]  # type: ignore[index]
                except Exception:
                    coords = None

        # Fallback: explicitly resolve nodes only if geometry missing
        if coords is None:
            try:
                nodes = way.get_nodes(resolve_missing=True)
                if nodes and len(nodes) >= 2:
                    coords = [(n.lon, n.lat) for n in nodes]
            except Exception as e:
                logger.debug(
                    f"Skipping way {getattr(way, 'id', '?')}: cannot resolve nodes ({e})"
                )
                continue

        if not coords or len(coords) < 2:
            continue

        # Determine geometry type
        if len(coords) >= 4 and coords[0] == coords[-1]:
            geom = ShapelyPolygon(coords)
        else:
            geom = LineString(coords)

        attrs = {"osmid": way.id, "element_type": "way"}
        # Add all tags
        for key, value in way.tags.items():
            attrs[key] = value
        features.append({"geometry": geom, **attrs})

        # Store way geometry for relation processing
        way_lookup[way.id] = geom

    # Process relations - handle multipolygons and other relation types
    try:
        if hasattr(result, "relations") and result.relations:
            for relation in result.relations:
                relation_type = relation.tags.get("type", "").lower()

                # Handle multipolygon relations (most common for areas)
                if relation_type == "multipolygon":
                    geom = _build_multipolygon_from_relation(
                        relation, way_lookup, logger
                    )
                    if geom is not None:
                        attrs = {"osmid": relation.id, "element_type": "relation"}
                        # Add all tags
                        for key, value in relation.tags.items():
                            attrs[key] = value
                        features.append({"geometry": geom, **attrs})
                    else:
                        logger.debug(
                            f"Could not build geometry for multipolygon relation {relation.id} "
                            "(member ways may be missing from result)"
                        )
                else:
                    # Log unsupported relation types for future implementation
                    logger.debug(
                        f"Skipping relation {relation.id} with type '{relation_type}' "
                        "(only multipolygon relations are currently supported)"
                    )
    except Exception as e:
        # Log unexpected errors when accessing relations for debugging
        # This helps identify issues with the overpy library or unexpected API changes
        logger.warning(
            f"Unexpected error while processing relations (skipping): {e}",
            exc_info=True,
        )

    if not features:
        # Return empty GeoDataFrame with proper structure
        return gpd.GeoDataFrame(
            columns=["geometry", "osmid", "element_type"], crs="EPSG:4326"
        )

    gdf = gpd.GeoDataFrame(features, crs="EPSG:4326")
    return gdf


def load_overpass_features(
    *,
    geometry: Optional[Any] = None,
    place: Optional[str] = None,
    region: Optional[Any] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    tags: Dict[str, Union[str, bool]] = None,
    element_type: str = "nwr",
    use_cache: bool = True,
    force_refresh: bool = False,
    overpass_url: Optional[str] = None,
    timeout: int = 180,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load OSM features via Overpass API with caching and unified boundary handling.

    Args:
        geometry/place/region/bounds+crs: boundary spec (exactly one)
        crs: required when using bounds; otherwise inferred
        tags: Dictionary of OSM tags to filter (required)
        element_type: OSM element type - "node", "way", "relation", or "nwr" (all)
        use_cache: Enable caching
        force_refresh: Force fresh download
        overpass_url: Custom Overpass API endpoint (default: official public instance)
        timeout: Query timeout in seconds
        **kwargs: Additional arguments (currently unused)

    Returns:
        GeoDataFrame with OSM features

    Error semantics: CRS is required when using bounds.
    """
    logger = logging.getLogger(__name__)
    logger.info(
        f"Loading Overpass features with tags: {tags}, element_type: {element_type}"
    )

    if not tags:
        raise ValueError("Tags parameter is required and cannot be empty.")

    # Validate element_type early to provide clear error messages
    if element_type not in ("node", "way", "relation", "nwr"):
        raise ValueError(
            f"element_type must be one of 'node', 'way', 'relation', 'nwr', got '{element_type}'"
        )

    overpy = _get_overpy()
    logger.debug("Overpy library loaded successfully")

    logger.debug("Normalizing boundary input")
    boundary = normalize_boundary_to_wgs84(
        geometry=geometry, region=region, bounds=bounds, crs=crs, place=place
    )
    logger.info(f"Boundary normalized: {boundary.bounds_wgs84}")

    # Build cache key
    params = {
        "tags": tags,
        "bbox": boundary.bounds_wgs84,
        "place": place,
        "element_type": element_type,
        "crs": crs,
    }
    cache_key = build_key(domain="overpass", params=params, version="1")
    logger.debug(f"Cache key generated: {cache_key[:50]}...")
    cache = get_namespace_cache("overpass")
    codec = GeoParquetCodec(filename="data.parquet")

    def _query_overpass() -> gpd.GeoDataFrame:
        """Query Overpass API and convert to GeoDataFrame."""
        # Build Overpass query
        query = _build_overpass_query(boundary, tags, element_type, timeout)
        logger.info(f"Overpass query:\n{query}")

        # Execute query
        logger.info("Querying Overpass API")
        download_start = time.time()

        # Note: timeout is set in the Overpass QL query string, not in Overpass() constructor
        api = overpy.Overpass(url=overpass_url)
        try:
            result = api.query(query)
        except Exception as e:
            logger.error(f"Overpass API query failed: {e}")
            raise RuntimeError(f"Failed to query Overpass API: {e}") from e

        # Log response summary (counts)
        try:
            nodes_count = len(getattr(result, "nodes", []))
            ways_count = len(getattr(result, "ways", []))
            relations_count = (
                len(getattr(result, "relations", []))
                if hasattr(result, "relations")
                else 0
            )
            logger.info(
                f"Overpass API response: {nodes_count} nodes, {ways_count} ways, {relations_count} relations"
            )
        except Exception as e:
            logger.debug(f"Failed to summarize Overpass response: {e}")

        download_time = time.time() - download_start
        logger.info(f"Overpass query completed in {download_time:.1f}s")

        # Convert to GeoDataFrame
        logger.debug("Converting Overpass result to GeoDataFrame")
        gdf = _overpass_result_to_geodataframe(result, tags)
        logger.info(f"Converted to {len(gdf)} features")

        return gdf

    def _load() -> gpd.GeoDataFrame:
        gdf_raw = _query_overpass()
        # Apply spatial postprocessing
        logger.debug("Applying spatial postprocessing")
        return _loaders._apply_spatial_postprocessing(
            gdf_raw, boundary.bounds_wgs84, crs
        )

    if not use_cache:
        gdf = _load()
    else:
        gdf = cache.get_or_set(
            cache_key,
            _load,
            codec=codec,
            mem=True,
            disk=True,
            ttl=None,
            lock_timeout=300.0,
            force=force_refresh,
            lock_expire=300.0,
        )

    # Attach metadata
    attach_layer_metadata(
        gdf,
        {
            "source": "OSM_Overpass",
            "parameters": {
                "tags": tags,
                "place": place,
                "bounds": boundary.bounds_wgs84,
                "element_type": element_type,
            },
            "crs": boundary.crs,
        },
    )

    logger.info(f"Feature loading complete: {len(gdf)} features")
    return gdf
