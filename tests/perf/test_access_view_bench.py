"""An access view on a London-size grid (200 000 squares) answers in under a second.

``GET /access/{key}/view`` computes per request (``ghsci.indicators.access_views``):
it reads the walking distance of every sample point, the people and the region shares, and
for a custom-area file the areas' stored cell shares. Seeded straight at the
repositories (computing the distances is slow and not what is timed): one region,
200 000 squares in it, 50 areas of 4 000 squares, and published result sets of
``bar`` at the GHSCI method. Timed through the route, warm (the second request),
on DuckDB.

Run: ``.venv/bin/pytest -m performance tests/perf/test_access_view_bench.py -s``.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from tests._support.access_view_city import KEY, AccessCity, access_city

pytestmark = pytest.mark.performance

SQUARES = 200_000
AREAS = 50
BUDGET_S = 1.0


@pytest.fixture(scope="module")
def city(tmp_path_factory: pytest.TempPathFactory) -> Iterator[AccessCity]:
    started = time.perf_counter()
    with access_city(
        tmp_path_factory.mktemp("access-view-bench"),
        squares=SQUARES,
        columns=500,
        areas=AREAS,
    ) as seeded:
        print(f"\nseeded {SQUARES} squares in {time.perf_counter() - started:.1f}s")
        yield seeded


@pytest.mark.parametrize("unit", ["region", "area"])
@pytest.mark.parametrize("statistic", ["share_within", "median_distance"])
def test_a_view_of_a_london_size_grid_answers_within_a_second(
    city: AccessCity, unit: str, statistic: str
) -> None:
    client, project_id, file_id = city.client, city.project_id, city.file_id
    params = {
        "unit": "region" if unit == "region" else f"area:{file_id}",
        "threshold_m": 800,
        "statistic": statistic,
    }
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        response = client.get(
            f"/api/v1/projects/{project_id}/access/{KEY}/view", params=params
        )
        timings.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
    body = response.json()
    assert body["exploratory"] is True
    assert len(body["groups"]) == (1 if unit == "region" else AREAS)
    print(f"\n{unit} {statistic}: " + ", ".join(f"{t:.3f}s" for t in timings))
    assert min(timings[1:]) < BUDGET_S
