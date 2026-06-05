"""Test factories and assertion helpers (public test surface).

Per `docs/architecture/15_TESTING.md`:
- Factories produce typed Pydantic objects for kernel and contract tests
  without touching the DB.
- Assertion helpers enforce architectural invariants (fingerprint
  determinism, value-column-union conformance, deterministic result rows).

Most factories raise NotImplementedError until the underlying canonical
types ship in M1+. The harness exists from M0 so subsequent milestones
can fill in factories incrementally without breaking tests written
against the public surface.
"""

from ghsci.testing.assertions import (
    assert_fingerprint_deterministic,
    assert_result_rows,
    assert_value_type_conformance,
)
from ghsci.testing.factories import (
    OSM_TEST_METADATA,
    make_feature,
    make_feature_relationship,
    make_indicator_result_set,
    make_observation,
    make_osm_source,
    make_population_source,
    make_project_config,
    make_project_sources,
    make_scenario,
)
from ghsci.testing.geocoding import FakeGeocodingService, make_geocode_result

__all__ = [
    "OSM_TEST_METADATA",
    "FakeGeocodingService",
    "assert_fingerprint_deterministic",
    "assert_result_rows",
    "assert_value_type_conformance",
    "make_feature",
    "make_feature_relationship",
    "make_geocode_result",
    "make_indicator_result_set",
    "make_observation",
    "make_osm_source",
    "make_population_source",
    "make_project_config",
    "make_project_sources",
    "make_scenario",
]
