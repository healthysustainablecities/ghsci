from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import shapely


class Region:
    """
    Study region boundary with spatial operations.

    Internal storage uses GeoDataFrame for full GeoPandas functionality.

    Examples:
        # Create from place name
        region = Region.from_place("Turin, Italy")

        # Create from bounds
        region = Region.from_bounds((7.6, 45.0, 7.8, 45.2), crs="EPSG:4326")

    """

    def __init__(self, geometry: shapely.Polygon, crs: str, name: str | None = None):
        """Initialize from Shapely Polygon."""
        if not isinstance(geometry, shapely.geometry.Polygon):
            raise TypeError(
                f"Geometry must be a Shapely Polygon, got: {type(geometry)}"
            )

        if not geometry.is_valid:
            raise ValueError("Region geometry is not valid")

        if geometry.is_empty:
            raise ValueError("Region geometry is empty")

        # Store as GeoDataFrame for full GeoPandas functionality
        self._gdf = gpd.GeoDataFrame(
            [{"name": name or f"region_{id(self)}", "geometry": geometry}], crs=crs
        )

    @classmethod
    def _from_geodataframe(
        cls, gdf: gpd.GeoDataFrame, name: str | None = None
    ) -> "Region":
        """Private constructor from GeoDataFrame."""
        if gdf.empty:
            raise ValueError("GeoDataFrame is empty")

        # Union all geometries and extract single polygon
        union_geom = gdf.geometry.unary_union

        if isinstance(union_geom, shapely.geometry.Polygon):
            geometry = union_geom
        elif isinstance(union_geom, shapely.geometry.MultiPolygon):
            geometry = union_geom.geoms[0]
        else:
            raise ValueError(f"Geometry must be polygon, got: {type(union_geom)}")

        # Infer name if not provided
        if name is None:
            for col in ["name", "NAME", "region", "Region", "title"]:
                if col in gdf.columns:
                    name = str(gdf.iloc[0][col])
                    break
            if name is None:
                name = f"region_{id(gdf)}"

        return cls(geometry, str(gdf.crs), name)

    @classmethod
    def from_file(cls, path: str | Path, name: str | None = None) -> "Region":
        """Load from vector file (GeoJSON, Shapefile, etc.)."""
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")

        gdf = gpd.read_file(str(path))
        return cls._from_geodataframe(gdf, name)

    @classmethod
    def from_dict(cls, geojson_dict: dict, name: str | None = None) -> "Region":
        """Create from GeoJSON dictionary."""
        from shapely.geometry import shape

        if "features" in geojson_dict:
            gdf = gpd.GeoDataFrame.from_features(geojson_dict["features"])
        else:
            # Handle single Feature or Geometry
            geometry = shape(
                geojson_dict["geometry"] if "geometry" in geojson_dict else geojson_dict
            )
            gdf = gpd.GeoDataFrame([{"geometry": geometry}], crs="EPSG:4326")

        return cls._from_geodataframe(gdf, name)

    @classmethod
    def from_geodataframe(
        cls, gdf: gpd.GeoDataFrame, name: str | None = None
    ) -> "Region":
        """Create from GeoDataFrame."""
        return cls._from_geodataframe(gdf, name)

    @classmethod
    def from_bounds(
        cls,
        bounds: tuple[float, float, float, float],
        crs: str,
        name: str | None = None,
    ) -> "Region":
        """Create from bounding box (minx, miny, maxx, maxy)."""
        from shapely.geometry import box

        minx, miny, maxx, maxy = bounds
        geometry = box(minx, miny, maxx, maxy)
        return cls(geometry, crs, name)

    @classmethod
    def from_place(cls, place_name: str, name: str | None = None) -> "Region":
        """Create from place name using OSMnx."""
        try:
            import osmnx as ox

            gdf = ox.geocoder.geocode_to_gdf(place_name)
            return cls._from_geodataframe(gdf, name or place_name)
        except ImportError:
            raise ImportError(
                "OSMnx is required for from_place method. Install with: pip install osmnx"
            )

    @property
    def geometry(self) -> shapely.Polygon:
        """Shapely Polygon geometry."""
        return self._gdf.geometry.iloc[0]

    @property
    def crs(self) -> str:
        """Coordinate reference system."""
        return str(self._gdf.crs)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Bounding box (minx, miny, maxx, maxy) for data clipping."""
        return self._gdf.total_bounds

    @property
    def centroid(self) -> shapely.Point:
        """Centroid point."""
        return self._gdf.geometry.iloc[0].centroid

    @property
    def name(self) -> str:
        """Region name."""
        return self._gdf.iloc[0]["name"]

    @name.setter
    def name(self, value: str):
        """Set region name."""
        self._gdf.at[self._gdf.index[0], "name"] = value

    def to_crs(self, crs: str) -> "Region":
        """Transform to different CRS."""
        new_region = Region.__new__(Region)
        new_region._gdf = self._gdf.to_crs(crs)
        return new_region

    def buffer(self, distance: float) -> "Region":
        """Create buffered region."""
        new_region = Region.__new__(Region)
        new_region._gdf = self._gdf.copy()
        new_region._gdf.geometry = new_region._gdf.geometry.buffer(distance)
        new_region._gdf.at[
            new_region._gdf.index[0], "name"
        ] = f"{self.name}_buffered_{distance}m"
        return new_region

    def contains(self, geometry: shapely.Geometry) -> bool:
        """Check if region contains geometry."""
        return self._gdf.geometry.iloc[0].contains(geometry)

    def intersects(self, geometry: shapely.Geometry) -> bool:
        """Check if region intersects geometry."""
        return self._gdf.geometry.iloc[0].intersects(geometry)

    def to_geodataframe(self) -> gpd.GeoDataFrame:
        """Convert to GeoDataFrame."""
        return self._gdf.copy()

    def to_geojson(self) -> dict:
        """Convert to GeoJSON Feature."""
        return {
            "type": "Feature",
            "properties": {"name": self.name},
            "geometry": shapely.geometry.mapping(self._gdf.geometry.iloc[0]),
        }

    def to_wkt(self) -> str:
        """Convert to Well-Known Text."""
        return self._gdf.geometry.iloc[0].wkt

    def to_wkb(self) -> bytes:
        """Convert to Well-Known Binary."""
        return self._gdf.geometry.iloc[0].wkb

    def to_bbox_dict(self) -> dict:
        """Bounding box as dictionary with CRS."""
        minx, miny, maxx, maxy = self._gdf.total_bounds
        return {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy, "crs": self.crs}

    def to_serializable_dict(self, *, precision: int = 7) -> dict[str, Any]:
        """
        Produce a deterministic, JSON-serializable snapshot of the region.

        Args:
            precision: Number of decimal places to use for numeric values.

        Returns:
            Dictionary containing stable region attributes suitable for hashing.
        """
        bounds = [round(float(coord), precision) for coord in self.bounds]
        centroid = self.centroid
        centroid_coords = [
            round(float(centroid.x), precision),
            round(float(centroid.y), precision),
        ]

        return {
            "name": self.name,
            "crs": self.crs,
            "bounds": bounds,
            "centroid": centroid_coords,
        }

    def __repr__(self) -> str:
        """String representation."""
        return f"Region(name='{self.name}', crs='{self.crs}')"

    def __str__(self) -> str:
        """String representation."""
        return self.__repr__()
