# datasource/raster_source.py

import rasterio
from .base import DataSource, register_datasource

@register_datasource('raster')
class RasterSource(DataSource):
    def load(self, bounds=None, filter_expr=None):
        path = self.cfg['path']
        with rasterio.open(path) as src:
            window = src.window(*bounds) if bounds else None
            arr = src.read(1, window=window)
            profile = src.profile
        return arr, profile