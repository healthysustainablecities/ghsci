from .base import ResultSet, ResultSetFactory
from ghsci.spatial.core.datasources.constants import OSMNX

@ResultSetFactory.register(OSMNX)
class OsmnxResultSet(ResultSet):
    def __init__(self, data, options=None):
        super().__init__(data, options)

    