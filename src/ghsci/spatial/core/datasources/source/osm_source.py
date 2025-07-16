# datasource/osm_source.py

from typing import Any

from .base import DataSource, register_datasource

@register_datasource('osm')
class OSMSource(DataSource[Any]):
    """
    Data source for OpenStreetMap data.
    
    Supports filtering by tags and geographic bounds, delegating
    the actual implementation to a backend (PBF, DuckDB, etc).
    """
    

    def customize_resultset(self, resultset):
        # Custom column filtering logic
        data = resultset.get_data()
        columns_to_keep = self.options.get('columns', ['osmid', 'highway', 'geometry'])
        if 'geometry' not in columns_to_keep:
            columns_to_keep.append('geometry')
        if hasattr(data, 'columns') and hasattr(data, 'query'):
            existing_cols = [col for col in columns_to_keep if col in data.columns]
            data = data[existing_cols]
            resultset.data = data
        return resultset