import geopandas as gpd
from typing import Optional, Union
from pathlib import Path

class Region:
    """
    Represents a region of interest for indicator calculations.
    Can be loaded from GeoJSON, Shapefile, or any vector file supported by GeoPandas.
    """
    def __init__(self, gdf: gpd.GeoDataFrame, name: Optional[str] = None):
        if gdf.empty:
            raise ValueError("Region: Provided GeoDataFrame is empty.")
        self.gdf = gdf
        self.name = name or self._infer_name()

    @classmethod
    def from_file(cls, path: Union[str, Path], name: Optional[str] = None) -> "Region":
        """
        Load a region from a vector file (GeoJSON, Shapefile, etc.).
        """
        gdf = gpd.read_file(str(path))
        return cls(gdf, name=name)

    @classmethod
    def from_geojson(cls, geojson: Union[str, dict], name: Optional[str] = None) -> "Region":
        """
        Load a region from a GeoJSON string or dict.
        """
        gdf = gpd.read_file(geojson) if isinstance(geojson, str) else gpd.GeoDataFrame.from_features(geojson["features"])
        return cls(gdf, name=name)

    @property
    def geometry(self):
        """Return the geometry (as a GeoSeries or shapely object)."""
        return self.gdf.geometry

    @property
    def crs(self):
        return self.gdf.crs

    @property
    def bounds(self):
        return self.gdf.total_bounds

    def _infer_name(self):
        # Try to infer a name from the GeoDataFrame if possible
        for col in ["name", "NAME", "region", "Region"]:
            if col in self.gdf.columns:
                return str(self.gdf.iloc[0][col])
        return None

    def to_geodataframe(self) -> gpd.GeoDataFrame:
        return self.gdf
