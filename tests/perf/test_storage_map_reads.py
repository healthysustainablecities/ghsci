"""Comparable, real-port viewport reads on the existing synthetic city fixture.

Run with GHSCI_BENCH_BACKEND=duckdb GHSCI_BENCH_SCALE=medium and
--benchmark-json=<report>. Seeding is outside the timed region; these are warm
reads, not city workflow or cold-I/O certification.
"""

from typing import Any

import pytest
from shapely.geometry import shape

from ghsci.storage._geojson import enrich_geojson, scenario_geojson


@pytest.mark.parametrize(
    "scenario,reference",
    [(False, False), (True, False), (True, True)],
    ids=["baseline", "scenario", "scenario_materialized_reference"],
)
def test_viewport_with_population(
    seeded_project_backend: Any,
    benchmark: Any,
    scenario: bool,
    reference: bool,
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
            name=f"map-read-benchmark-{reference}",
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

    def read() -> Any:
        if not reference:
            return pb.feature.list_current_features_geojson(**args)
        # The pre-optimization algorithm is a correctness/performance oracle,
        # not a second runtime implementation. grid_cell is canonically 4326.
        return enrich_geojson(
            scenario_geojson(
                pb.feature.list_current_features(
                    feature_type_slug="grid_cell",
                    scenario_id=sid,
                ),
                src_crs="EPSG:4326",
                bbox=args["bbox"],
                limit=100,
            ),
            observations=pb.observation,
            feature_type_slug="grid_cell",
            scenario_id=sid,
            attribute_keys=["population_total"],
        )

    result = benchmark.pedantic(
        read,
        rounds=10,
        iterations=1,
    )
    assert result == expected
    benchmark.extra_info.update({"fixture": counts, "returned_features": len(result)})
