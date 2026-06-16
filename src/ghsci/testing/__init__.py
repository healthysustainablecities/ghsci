"""Test factories (public test surface).

Per `docs/architecture/15_TESTING.md`: the factories produce typed Pydantic
config + source objects for kernel and contract tests without touching the DB.
``make_project_config`` (+ ``make_project_sources`` / ``make_osm_source`` /
``make_population_source``) is the single authoritative ``ProjectConfig`` builder.
"""

from ghsci.testing.factories import (
    OSM_TEST_METADATA,
    make_osm_source,
    make_population_source,
    make_project_config,
    make_project_sources,
)
from ghsci.testing.geocoding import FakeGeocodingService, make_geocode_result

__all__ = [
    "OSM_TEST_METADATA",
    "FakeGeocodingService",
    "make_geocode_result",
    "make_osm_source",
    "make_population_source",
    "make_project_config",
    "make_project_sources",
]
