from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Tuple, Union

import geopandas as gpd
import shapely
from pyproj import CRS

if TYPE_CHECKING:
    from ghsci.spatial.region import Region


def no_boundary_params_provided(**kwargs: Any) -> bool:
    """Return True if none of the boundary-defining parameters are provided.

    Expected keys in kwargs: `geometry`, `place`, `region`, `bounds`, `crs`.
    Keys are considered missing when they are None or empty/blank (for strings
    and sequences):
      - place/crs: None or blank string
      - bounds: None or empty tuple/list

    Unknown kwargs are ignored.
    """
    geometry = kwargs.get("geometry")
    place = kwargs.get("place")
    region = kwargs.get("region")
    bounds = kwargs.get("bounds")
    crs = kwargs.get("crs")

    is_missing_geometry = geometry is None
    is_missing_place = (place is None) or (
        isinstance(place, str) and place.strip() == ""
    )
    is_missing_region = region is None
    is_missing_bounds = bounds is None or (
        isinstance(bounds, (list, tuple)) and len(bounds) == 0
    )
    is_missing_crs = (crs is None) or (isinstance(crs, str) and str(crs).strip() == "")

    return (
        is_missing_geometry
        and is_missing_place
        and is_missing_region
        and is_missing_bounds
        and is_missing_crs
    )


def normalize_geometry_from_kwargs(**kwargs: Any) -> Tuple[shapely.Geometry, str]:
    """Normalize geometry inputs provided via kwargs.

    Accepts the unified keys: `geometry`, `place`, `region`, `bounds`, `crs`.
    Raises a ValueError if none of geometry/place/region/bounds are present.
    """
    if no_boundary_params_provided(**kwargs):
        raise ValueError("Must provide one of: geometry, place, region, or bounds")
    return normalize_geometry_input(
        geometry=kwargs.get("geometry"),
        place=kwargs.get("place"),
        region=kwargs.get("region"),
        bounds=kwargs.get("bounds"),
        crs=kwargs.get("crs"),
    )


def normalize_boundary_from_kwargs(**kwargs: Any) -> "Boundary":
    """Normalize boundary inputs provided via kwargs and return a Boundary.

    Accepts the unified keys: `geometry`, `place`, `region`, `bounds`, `crs`.
    Raises a ValueError if none of geometry/place/region/bounds are present.
    """
    if no_boundary_params_provided(**kwargs):
        raise ValueError("Must provide one of: geometry, place, region, or bounds")
    return normalize_boundary_to_wgs84(
        geometry=kwargs.get("geometry"),
        place=kwargs.get("place"),
        region=kwargs.get("region"),
        bounds=kwargs.get("bounds"),
        crs=kwargs.get("crs"),
    )


def normalize_geometry_input(
    geometry: Optional[Union[str, Path, shapely.Geometry, gpd.GeoDataFrame]] = None,
    place: Optional[str] = None,
    region: Optional["Region"] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, CRS]] = None,
) -> Tuple[shapely.Geometry, str]:
    """
    Normalize different geometry inputs to (geometry, crs) tuple.

    Args:
        geometry: Shapely geometry, GeoDataFrame, or file path
        place: Place name (e.g., "Turin, Italy") - uses OSMnx geocoding
        region: Region object with .geometry and .crs attributes
        bounds: (minx, miny, maxx, maxy) tuple
        crs: Coordinate reference system. Required for bounds and for bare Shapely
             geometry inputs that lack an inherent CRS.

    Returns:
        Tuple of (geometry, crs_string)

    Raises:
        ValueError: If no valid input provided or invalid inputs
        FileNotFoundError: If file path doesn't exist
    """
    # Optimized input validation - count non-None values
    inputs = [geometry, place, region, bounds]
    provided = sum(1 for x in inputs if x is not None)

    if provided == 0:
        raise ValueError(
            "Must provide exactly one of: region, geometry, bounds, or place"
        )
    elif provided > 1:
        raise ValueError(
            "Must provide exactly one of: region, geometry, bounds, or place (not multiple)"
        )

    # Normalize CRS once for bounds case
    normalized_crs = _normalize_crs(crs) if crs is not None else None

    # If bounds are provided, CRS must be specified (project-wide rule)
    if bounds is not None and normalized_crs is None:
        raise ValueError("CRS parameter is required when using bounds")

    if place is not None:
        return _handle_place_name(place)
    elif region is not None:
        return _handle_region(region)
    elif bounds is not None:
        return _handle_bounds(bounds, normalized_crs)
    else:  # geometry is not None
        return _handle_geometry(geometry, normalized_crs)


@dataclass(frozen=True)
class Boundary:
    """Canonical boundary representation for spatial operations."""

    geometry: shapely.Geometry
    crs: str

    @property
    def bounds(self) -> Tuple[float, float, float, float]:
        """Native bounds in the original CRS (minx, miny, maxx, maxy)."""
        return self.geometry.bounds

    @property
    def geometry_wgs84(self) -> shapely.Geometry:
        """Geometry reprojected to WGS84 (EPSG:4326)."""
        return _to_wgs84(self.geometry, self.crs)

    @property
    def bounds_wgs84(self) -> Tuple[float, float, float, float]:
        """Bounds of the WGS84 geometry (minx, miny, maxx, maxy)."""
        poly = self.geometry_wgs84
        minx, miny, maxx, maxy = poly.bounds
        return (minx, miny, maxx, maxy)


def _to_wgs84(geom: shapely.Geometry, crs: str) -> shapely.Geometry:
    """Transform geometry to WGS84 using GeoPandas."""
    if str(crs).upper() in {"EPSG:4326", "WGS84", "WGS 84"}:
        return geom
    gdf = gpd.GeoDataFrame([1], geometry=[geom], crs=crs)
    return gdf.to_crs("EPSG:4326").geometry.iloc[0]


def normalize_boundary_to_wgs84(
    *,
    geometry: Optional[Union[str, Path, shapely.Geometry, gpd.GeoDataFrame]] = None,
    region: Optional["Region"] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, CRS]] = None,
    place: Optional[str] = None,
) -> Boundary:
    """Normalize input and return a Boundary.

    Note: WGS84 representations are exposed via properties on Boundary.
    """
    geom, geom_crs = normalize_geometry_input(
        geometry=geometry, region=region, bounds=bounds, crs=crs, place=place
    )
    return Boundary(geometry=geom, crs=geom_crs)


def with_normalized_boundary(func):
    """Decorator injecting a precomputed Boundary into the wrapped function.
    The wrapped function must accept a keyword-only parameter `boundary: Boundary`.
    """
    from functools import wraps

    @wraps(func)
    def wrapper(*args, **kwargs):
        # Interpret first positional argument as boundary spec if provided
        if args:
            first = args[0]
            # Map to keyword based on type
            provided_bounds = False
            if isinstance(first, (str, Path)):
                kwargs.setdefault("place", first)
            elif isinstance(first, tuple) and len(first) == 4:
                kwargs.setdefault("bounds", first)
                provided_bounds = True
            else:
                # Attempt to detect shapely geometry / GeoDataFrame / Region-like
                try:
                    import geopandas as _gpd
                    import shapely as _shp
                except Exception:
                    _shp = None
                    _gpd = None
                if _shp is not None and isinstance(first, _shp.Geometry):
                    kwargs.setdefault("geometry", first)
                elif _gpd is not None and isinstance(first, _gpd.GeoDataFrame):
                    kwargs.setdefault("geometry", first)
                elif hasattr(first, "geometry") and hasattr(first, "crs"):
                    kwargs.setdefault("region", first)
            # Drop the consumed positional argument
            args = args[1:]

        # Extract boundary spec from kwargs
        try:
            boundary = normalize_boundary_to_wgs84(
                geometry=kwargs.pop("geometry", None),
                region=kwargs.pop("region", None),
                bounds=kwargs.pop("bounds", None),
                crs=kwargs.get(
                    "crs", None
                ),  # do not pop: used by wrapped for reprojection
                place=kwargs.pop("place", None),
            )
        except ValueError as e:
            # Provide friendlier message for invalid bbox to satisfy existing expectations
            if "bounds" in kwargs or (
                "provided_bounds" in locals() and provided_bounds
            ):
                raise ValueError(
                    "Left coordinate must be less than right coordinate"
                ) from e
            raise
        kwargs["boundary"] = boundary
        return func(*args, **kwargs)

    return wrapper


def _handle_place_name(place_name: str) -> Tuple[shapely.Geometry, str]:
    """Handle place name input using OSMnx geocoding."""
    if not place_name or not place_name.strip():
        raise ValueError("Place name cannot be empty")

    # Check for common invalid place names
    invalid_places = ["unknown location", "unknown", "none", "null", "undefined", ""]
    if place_name.lower().strip() in invalid_places:
        raise ValueError(
            f"Invalid place name: '{place_name}'. Please provide a valid city, region, or country name."
        )

    try:
        import osmnx as ox

        gdf = ox.geocoder.geocode_to_gdf(place_name)
        if gdf.empty:
            raise ValueError(
                f"No location found for '{place_name}'. Please check the spelling and try a more specific location (e.g., 'Turin, Italy' instead of just 'Turin')."
            )
        return gdf.geometry.iloc[0], str(gdf.crs)
    except ImportError:
        raise ImportError(
            "OSMnx is required for place name geocoding. Install with: pip install osmnx"
        )
    except Exception as e:
        if "geocoding" in str(e).lower() or "nominatim" in str(e).lower():
            raise ValueError(
                f"Unable to find location '{place_name}'. Please check the spelling and try a more specific location (e.g., 'Turin, Italy' instead of just 'Turin')."
            )
        else:
            raise ValueError(f"Failed to process location '{place_name}': {e}")


def _handle_region(region: object) -> Tuple[shapely.Geometry, str]:
    """Handle Region object input."""
    try:
        return region.geometry, _normalize_crs(region.crs)
    except AttributeError:
        raise ValueError("Region object must have 'geometry' and 'crs' attributes")


def _handle_bounds(
    bounds: Tuple[float, float, float, float], crs: str
) -> Tuple[shapely.Geometry, str]:
    """Handle bounds tuple input."""
    if crs is None:
        raise ValueError("CRS parameter is required when using bounds")

    # Validate bounds format
    if len(bounds) != 4:
        raise ValueError(
            f"Bounds must be a 4-tuple (minx, miny, maxx, maxy), got {len(bounds)} values"
        )

    minx, miny, maxx, maxy = bounds

    # Validate bounds values
    if minx >= maxx:
        raise ValueError(
            f"Invalid bounds: minx ({minx}) must be less than maxx ({maxx})"
        )
    if miny >= maxy:
        raise ValueError(
            f"Invalid bounds: miny ({miny}) must be less than maxy ({maxy})"
        )

    return shapely.box(minx, miny, maxx, maxy), crs


def _handle_geometry(
    geometry: Union[str, Path, shapely.Geometry, gpd.GeoDataFrame], crs: Optional[str]
) -> Tuple[shapely.Geometry, str]:
    """Handle geometry input (Shapely, GeoDataFrame, or file path)."""
    # File path
    if isinstance(geometry, (str, Path)):
        return _handle_file_path(geometry)

    # GeoDataFrame
    if isinstance(geometry, gpd.GeoDataFrame):
        return _handle_geodataframe(geometry)

    # Shapely geometry
    if isinstance(geometry, shapely.Geometry):
        if crs is None:
            raise ValueError("CRS parameter is required when using a Shapely geometry")
        return geometry, crs

    # Fallback detection for edge cases
    if hasattr(geometry, "__geo_interface__") or hasattr(geometry, "geoms"):
        if crs is None:
            raise ValueError("CRS parameter is required when using a Shapely geometry")
        return geometry, crs

    raise ValueError(f"Unsupported geometry type: {type(geometry)}")


def _handle_file_path(path: Union[str, Path]) -> Tuple[shapely.Geometry, str]:
    """Handle file path input."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    try:
        gdf = gpd.read_file(path)  # Path object works directly
        if gdf.empty:
            raise ValueError(f"No geometries found in file: {path}")
        return gdf.geometry.iloc[0], _normalize_crs(gdf.crs)
    except (ValueError, FileNotFoundError):
        raise  # Re-raise specific exceptions
    except Exception as e:
        raise ValueError(f"Failed to read file {path}: {e}")


def _handle_geodataframe(gdf: gpd.GeoDataFrame) -> Tuple[shapely.Geometry, str]:
    """Handle GeoDataFrame input."""
    if gdf.empty:
        raise ValueError("GeoDataFrame is empty - cannot extract geometry")

    if gdf.crs is None:
        raise ValueError("GeoDataFrame must have a CRS defined")

    return gdf.geometry.iloc[0], _normalize_crs(gdf.crs)


def _normalize_crs(crs: Optional[Union[str, CRS]]) -> str:
    """Normalize CRS to string format."""
    if crs is None:
        return "EPSG:4326"

    # If already a string, return as is
    if isinstance(crs, str):
        return crs

    # If it's a pyproj.CRS object, convert to string
    if isinstance(crs, CRS):
        return str(crs)

    # Fallback for other CRS-like objects
    try:
        return str(crs)
    except Exception:
        raise ValueError(f"Invalid CRS format: {crs}")


def flip_coordinates_for_maplibre(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Flip coordinates in GeoDataFrame from lat/lon (y/x) to lon/lat (x/y) for MapLibre compatibility.

    OSM data typically comes in lat/lon order, but MapLibre expects lon/lat order.
    This function swaps x and y coordinates for geometries in EPSG:4326 CRS.

    Args:
        gdf: GeoPandas GeoDataFrame

    Returns:
        GeoDataFrame with flipped coordinates (if CRS is EPSG:4326)
    """
    import logging

    logger = logging.getLogger(__name__)

    try:
        from shapely import ops

        # Only flip if CRS is EPSG:4326 (WGS84) - typical for OSM data
        if gdf.crs is None:
            # Assume WGS84 if no CRS is set (common for OSM data)
            crs_str = "EPSG:4326"
        else:
            crs_str = str(gdf.crs).upper()

        # Check if it's WGS84
        is_wgs84 = "EPSG:4326" in crs_str or "WGS84" in crs_str or "WGS 84" in crs_str

        if not is_wgs84:
            # Not WGS84, no need to flip
            return gdf

        # Flip coordinates: swap x and y
        def swap_xy(x, y, z=None):
            if z is not None:
                return (y, x, z)
            return (y, x)

        # Apply coordinate swap to all geometries
        gdf_flipped = gdf.copy()
        gdf_flipped.geometry = gdf_flipped.geometry.apply(
            lambda geom: ops.transform(swap_xy, geom) if geom is not None else geom
        )

        logger.debug(f"Flipped coordinates for MapLibre compatibility (EPSG:4326)")
        return gdf_flipped

    except Exception as e:
        logger.warning(
            f"Failed to flip coordinates: {e}. Returning original GeoDataFrame."
        )
        return gdf
