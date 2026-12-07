"""The green-space indicators: LPUGS access (a destination of the registry) and green
cover (ADR 0019)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators.builtins.accessibility import (
    _matches_predicate,
    destination_rows,
)
from ghsci.indicators.builtins.destinations import ROUTED
from ghsci.indicators.builtins.green_space import (
    compute_green_cover,
    compute_green_index,
    compute_grid_green_cover,
    compute_grid_green_index,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.orchestration.resolver import _resolve_schedulable_indicator_slugs
from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

LPUGS = next(d for d in ROUTED if d.key == "large_public_green_space")
FAMILY = {
    "sp_distance_large_public_green_space_m",
    "sp_access_large_public_green_space_score",
    "pct_access_500m_large_public_green_space_score",
    "pop_pct_access_500m_large_public_green_space_score",
    "grid_green_cover_pct",
    "green_cover_pct",
    "grid_green_index",
    "green_index",
}


@pytest.fixture
def empty_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


def test_every_project_schedules_the_family(empty_backend: Any) -> None:
    schedulable = _resolve_schedulable_indicator_slugs(
        loader_classes=planned_loader_classes(make_project_config()),
        project_backend=empty_backend,
        params_by_role={"raster_grid": {"attribute_key": "population_total"}},
    )
    assert FAMILY <= set(schedulable)


def _space(area_ha: float) -> Any:
    return SimpleNamespace(
        id=uuid4(), type_slug="open_space", attributes_json={"area_ha": area_ha}
    )


def test_a_green_space_is_green_and_at_least_one_hectare() -> None:
    green_small, green_one, grey_large, unseen = (
        _space(0.9),
        _space(1.0),
        _space(5.0),
        _space(2.0),
    )
    rows = [green_small, green_one, grey_large, unseen]
    inputs = {
        "destinations": rows,
        # ``projection="values"``: a space no clear pixel saw has no flag at all
        "destination_flags": {
            green_small.id: 1.0,
            green_one.id: 1.0,
            grey_large.id: 0.0,
        },
    }
    eligible = destination_rows(inputs, LPUGS)
    assert eligible == [green_small, green_one]
    # legacy's test is aos_ha_public >= 1, under every methodology (the 1.5 ha
    # large open space is ``>`` under legacy_v4_16)
    for version in ("legacy_v0", "v1", "legacy_v4_16"):
        policy = resolve_methodology(version)
        kept = [r for r in eligible if _matches_predicate(r, LPUGS, policy)]
        assert kept == [green_one], version


def test_a_destination_without_a_required_observation_routes_to_every_row() -> None:
    plain = next(d for d in ROUTED if d.key == "public_open_space_any")
    rows = [_space(0.1), _space(3.0)]
    assert destination_rows({"destinations": rows}, plain) == rows


def test_green_cover_is_the_green_share_in_percent() -> None:
    region, cell = uuid4(), uuid4()
    batch = compute_green_cover(None, {"green": {region: 0.4235}}, None)  # type: ignore[arg-type]
    assert batch.feature_ids == [region]
    assert batch.values == [pytest.approx(42.35)]
    grid = compute_grid_green_cover(None, {"green": {cell: 1.0}}, None)  # type: ignore[arg-type]
    assert grid.values == [100.0]


def test_the_green_index_is_the_mean_ndvi_as_measured() -> None:
    region, cell, bare = uuid4(), uuid4(), uuid4()
    batch = compute_green_index(None, {"ndvi": {region: 0.4167}}, None)  # type: ignore[arg-type]
    assert batch.feature_ids == [region]
    assert batch.values == [0.4167]
    # bare ground and water read below zero, and stay so
    grid = compute_grid_green_index(None, {"ndvi": {cell: 0.61, bare: -0.08}}, None)  # type: ignore[arg-type]
    assert grid.feature_ids == [cell, bare]
    assert grid.values == [0.61, -0.08]


def test_the_green_index_is_published_for_the_grid_and_the_city() -> None:
    from ghsci.indicators.metrics import published_metrics

    metric = next(m for m in published_metrics() if m.key == "green_index")
    assert metric.label == "Vegetation greenness (NDVI)"
    assert metric.topic == "green_space"
    assert {g.grain: g.slug for g in metric.grains} == {
        "grid_cell": "grid_green_index",
        "region": "green_index",
    }
