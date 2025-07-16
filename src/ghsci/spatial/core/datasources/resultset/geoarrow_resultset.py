from ghsci.spatial.core.datasources.constants import GEOARROW

from .base import ResultSet, ResultSetFactory


@ResultSetFactory.register(GEOARROW)
class GeoArrowResultSet(ResultSet):
    
    def __init__(self, data, options=None):
        super().__init__(data, options)

    