"""Comparable, real-port viewport reads on the existing synthetic city fixture.

Run with GHSCI_BENCH_BACKEND=duckdb GHSCI_BENCH_SCALE=medium and
--benchmark-json=<report>. Seeding is outside the timed region; these are warm
reads, not city workflow or cold-I/O certification.
"""

from typing import Any

import pytest
from shapely.geometry import shape


@pytest.mark.parametrize("scenario", [False, True], ids=["baseline", "scenario"])
def test_viewport_with_population(
    seeded_project_backend: Any,
    benchmark: Any,
    scenario: bool,
) -> None:
    _, pb, project_id, snapshot_id, counts = seeded_project_backend
    first = pb.feature.list_current_features_geojson(
        feature_type_slug="grid_cell", limit=1
    )[0]
    west, south, east, north = shape(first.geometry).bounds
    dx, dy = (east - west) / 10, (north - south) / 10
    sid = (
        pb.scenario.create_scenario(
            project_id=project_id,
            name="map-read-benchmark",
            config_snapshot_id=snapshot_id,
        )
        if scenario
        else None
    )
    args = dict(
        feature_type_slug="grid_cell",
        bbox=(west + dx, south + dy, east - dx, north - dy),
        limit=100,
        scenario_id=sid,
        include_observations=["population_total"],
    )
    expected = pb.feature.list_current_features_geojson(**args)
    assert len(expected) == 1 and "population_total" in expected[0].properties
    result = benchmark.pedantic(
        lambda: pb.feature.list_current_features_geojson(**args),
        rounds=10,
        iterations=1,
    )
    assert result == expected
    benchmark.extra_info.update({"fixture": counts, "returned_features": len(result)})
