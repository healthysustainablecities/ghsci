# datasource/osm_source.py

import geopandas as gpd
from typing import Optional, Tuple, List, Dict, Any
from .base import DataSource, register_datasource

@register_datasource('osm')
class OSMSource(DataSource[gpd.GeoDataFrame]):
    """
    Data source for OpenStreetMap data.
    
    Supports filtering by tags and geographic bounds, delegating
    the actual implementation to a backend (PBF, DuckDB, etc).
    """
    def load(self, bounds: Optional[Tuple[float, float, float, float]] = None, 
             filter_expr: Optional[str] = None) -> gpd.GeoDataFrame:
        """
        Load OSM data with optional filtering.
        
        Args:
            bounds: Optional bounding box (minx, miny, maxx, maxy)
            filter_expr: OSM tag filter expression (e.g., "highway IS NOT NULL")
            
        Returns:
            GeoDataFrame containing the requested OSM features
        """
        # Use provided filter or fallback to config or default
        tags = filter_expr or self.cfg.get('filter', 'highway IS NOT NULL')
        
        # Delegate actual loading to the backend
        raw = self.backend.load(bounds=bounds, tags=tags)
        
        # Get columns to keep from config or use defaults
        columns_to_keep = self.cfg.get('columns', ['osmid', 'highway', 'geometry'])
        
        # Ensure we always keep geometry
        if 'geometry' not in columns_to_keep:
            columns_to_keep.append('geometry')
            
        # Keep only desired columns if they exist in raw data
        existing_cols = [col for col in columns_to_keep if col in raw.columns]
        return raw[existing_cols]