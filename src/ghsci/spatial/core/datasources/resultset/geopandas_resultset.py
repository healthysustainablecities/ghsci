from ghsci.spatial.core.datasources.constants import GEOPANDAS

from .base import ResultSet, ResultSetFactory

@ResultSetFactory.register(GEOPANDAS)
class GeoPandasResultSet(ResultSet):
    
    def __init__(self, data, options=None):
        super().__init__(data, options)

    def transform_crs(self, crs, inplace=False):
        
        if crs is None:
            return self
        if self.data.crs is None:
            raise ValueError("Input GeoDataFrame has no CRS. Please set a CRS before transforming.")
        
        if inplace:
            self.data = self.data.to_crs(crs)
            return self
        else:
            return type(self)(self.data.to_crs(crs), self.options)

    def filter(self, expr, inplace=False) -> 'GeoPandasResultSet':
        """
        Filter the GeoDataFrame using a query expression.
        If inplace=True, mutate self and return self. Otherwise, return a new instance.
        """
        if expr is None:
            return self
        if inplace:
            self.data = self.data.query(expr)
            return self
        return GeoPandasResultSet(self.data.query(expr), self.options)

    @classmethod
    def supports_transform_crs(cls) -> bool:
        return True

    @classmethod
    def supports_filter(cls) -> bool:
        return True 