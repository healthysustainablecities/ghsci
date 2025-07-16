from .base import DataSource, register_datasource


@register_datasource("graph")
class GraphSource(DataSource):
    
    def customize_resultset(self, resultset):
        return resultset