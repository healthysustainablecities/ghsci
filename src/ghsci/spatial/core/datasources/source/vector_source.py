# datasource/vector_source.py

from typing import Any
from .base import DataSource, register_datasource


@register_datasource('vector')
class VectorSource(DataSource[Any]):
    
    def customize_resultset(self, resultset):
        return resultset