# backend/pbf_backend.py

from pyrosm import OSM
from .base import Backend, register_backend

@register_backend('pbf')
class PBFBackend(Backend):
    def __init__(self, path: str):
        self.path = path

    def load(self, bounds=None, tags=None):
        osm = OSM(self.path, bounding_box=bounds)
        if tags and 'highway' in tags:
            return osm.get_data_by_custom_criteria(
                {'highway': None},
                filter_type='keep', keep_ways=True, keep_nodes=False
            )
        return osm.get_data_by_custom_criteria(
            {}, filter_type='keep', keep_ways=True, keep_nodes=False
        )