# datasource/vector_source.py

import geopandas as gpd
from .base import DataSource, register_datasource

@register_datasource('vector')
class VectorSource(DataSource):
    def load(self, bounds=None, filter_expr=None):
        path = self.cfg['path']
        gdf = gpd.read_file(path, filter=filter_expr, bbox=bounds)
        return gdf.to_crs(self.cfg.get('crs','EPSG:4326'))