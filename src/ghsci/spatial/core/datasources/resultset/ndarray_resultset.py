from ghsci.spatial.core.datasources.constants import NDARRAY

from .base import ResultSet, ResultSetFactory

@ResultSetFactory.register(NDARRAY)
class NdarrayResultSet(ResultSet):
    def __init__(self, data, options=None):
        super().__init__(data, options)

    