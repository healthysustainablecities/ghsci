"""``grid_distance_<key>_m``: the walking distance per grid cell to the nearest
destination, the measurement the grid access score cuts at its threshold."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Hashable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar
from uuid import uuid4

import pytest
import shapely.geometry as sg

import ghsci.indicators.builtins.accessibility as accessibility
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins._params import GridDistanceParams
from ghsci.indicators.builtins.accessibility import DistanceProducerParams
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    grid_access_slug,
    grid_distance_slug,
)
from ghsci.indicators.builtins.grid_accessibility import (
    GridAccessibilityParams,
    _accessibility_kernel,
    _distance_kernel,
    _prepare_grid_routing,
    grid_distance_pt_any,
)
from ghsci.indicators.methodology import resolve_methodology
from tests.unit.test_accessibility_producers import (
    _crs4326_line_graph,
    _feat,
    _network_sentinel,
    _points,
)

pytestmark = pytest.mark.unit

_T = TypeVar("_T")
CONVENIENCE = next(d for d in ROUTED if d.key == "convenience")


def _inputs(tmp_path: Path, destinations: list[Any]) -> dict[str, Any]:
    """A 1 km street along y=0 (nodes every 100 m) and two cells on it, whose
    representative points are x=50 and x=950. Three sample points in the first
    cell, one in the second, so the v1 street support differs from one point per
    cell."""
    graph = _crs4326_line_graph([(x, 100.0) for x in range(0, 1000, 100)] + [(1000, 0)])
    return {
        "network": [_network_sentinel(graph, tmp_path)],
        "grid_cells": [
            _feat("grid_cell", sg.box(0, -10, 100, 10)),
            _feat("grid_cell", sg.box(900, -10, 1000, 10)),
        ],
        "regions": [_feat("region", sg.box(0, -10, 1000, 10))],
        "destinations": destinations,
        "sample_points": _points(
            [
                _feat("sample_point", sg.Point(x, 0), attrs={"n1": n1, "n2": n2})
                for x, n1, n2 in [
                    (20, "1", "2"),
                    (50, "1", "2"),
                    (80, "1", "2"),
                    (950, "10", "11"),
                ]
            ]
        ),
    }


def _poi(x: float) -> Any:
    return _feat("poi", sg.Point(x, 0), attrs={"category_id": "convenience"})


def _ctx(methodology: str = "legacy_v0", cache: Any = None) -> Any:
    return SimpleNamespace(
        methodology=resolve_methodology(methodology), shared_artifacts=cache
    )


def test_grid_distance_is_the_distance_the_score_cuts(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, [_poi(370)])
    near, far = (c.id for c in inputs["grid_cells"])

    distance = {
        r.feature_id: r
        for r in _distance_kernel(_ctx(), inputs, GridDistanceParams(), CONVENIENCE)
    }
    score = {
        r.feature_id: r.value
        for r in _accessibility_kernel(
            _ctx(), inputs, GridAccessibilityParams(), CONVENIENCE
        )
    }

    assert distance[near].value == pytest.approx(320.0)
    assert score[near] == 100.0
    assert distance[far].value == pytest.approx(580.0)
    assert score[far] == 0.0
    assert distance[near].lineage_json["origin"] == "representative_point"


def test_beyond_horizon_and_no_destination_are_null_not_zero(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, [_poi(370)])
    near, far = (c.id for c in inputs["grid_cells"])
    rows = {
        r.feature_id: r
        for r in _distance_kernel(
            _ctx(),
            inputs,
            GridDistanceParams(accessibility_distance_m=500.0),
            CONVENIENCE,
        )
    }
    assert rows[near].value == pytest.approx(320.0)
    assert rows[far].value is None and rows[far].quality_flag == "null"
    assert rows[far].lineage_json["reason"] == "beyond_max_distance"

    empty = list(
        _distance_kernel(
            _ctx(), _inputs(tmp_path, []), GridDistanceParams(), CONVENIENCE
        )
    )
    assert len(empty) == 2
    assert all(r.value is None and r.quality_flag == "null" for r in empty)
    assert {r.lineage_json["reason"] for r in empty} == {"no_destination_in_aoi"}


def _counting_search(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    searches: list[int] = []
    real = accessibility.nearest_destination_distances

    def counting(**kwargs: Any) -> Any:
        searches.append(1)
        return real(**kwargs)

    monkeypatch.setattr(accessibility, "nearest_destination_distances", counting)
    return searches


def test_one_search_serves_score_and_distance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches = _counting_search(monkeypatch)
    inputs = _inputs(tmp_path, [_poi(370)])
    ctx = _ctx(cache=RunScopedArtifactCache())

    list(_accessibility_kernel(ctx, inputs, GridAccessibilityParams(), CONVENIENCE))
    list(_distance_kernel(ctx, inputs, GridDistanceParams(), CONVENIENCE))

    assert len(searches) == 1


def test_equal_destination_lists_share_one_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every producer filters its destinations into a fresh list
    (``destination_rows``). Two producers alive at once (parallel dispatch) hold two
    lists of the same rows, and the search is still run once."""
    searches = _counting_search(monkeypatch)
    inputs = _inputs(tmp_path, [_poi(370)])
    routing = _prepare_grid_routing(_ctx(), inputs)
    assert routing is not None
    cache = RunScopedArtifactCache()
    held = [list(inputs["destinations"]), list(inputs["destinations"])]
    for rows in held:
        accessibility.nearest_destination_field(
            network_key=routing.network_key,
            rx_graph=routing.rx_graph,
            edge_index=routing.edge_index,
            network_crs=routing.network_crs,
            destination_rows=rows,
            destination=CONVENIENCE,
            max_distance_m=1500.0,
            policy=resolve_methodology("legacy_v0"),
            shared_artifacts=cache,
        )
    assert len(searches) == 1


@pytest.mark.parametrize("methodology", ["legacy_v4_16", "v1"])
def test_representative_origin_under_every_methodology(
    tmp_path: Path, methodology: str
) -> None:
    inputs = _inputs(tmp_path, [_poi(370)])
    rows = list(
        _distance_kernel(
            _ctx(methodology, RunScopedArtifactCache()),
            inputs,
            GridDistanceParams(),
            CONVENIENCE,
        )
    )
    assert [r.feature_id for r in rows] == [c.id for c in inputs["grid_cells"]]
    assert {r.lineage_json["origin"] for r in rows} == {"representative_point"}


def test_origin_cache_key_separates_supports(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, [_poi(370)])
    ctx = _ctx("v1", RunScopedArtifactCache())

    street = _prepare_grid_routing(ctx, inputs)
    representative = _prepare_grid_routing(ctx, inputs, origin_support="representative")

    assert street is not None and representative is not None
    assert street.origin_support == "street_samples" and len(street.origins) == 4
    assert representative.origin_support == "representative_point"
    assert [fid for fid, _ in representative.origins] == [
        c.id for c in inputs["grid_cells"]
    ]


def test_pt_any_distance_is_the_min_with_nulls() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    batch = grid_distance_pt_any(
        _ctx(),
        {"osm": {a: None, b: None, c: 300.0}, "gtfs": {a: 400.0, b: None, c: 200.0}},
        None,
    )
    assert {r.feature_id: r.value for r in batch_rows(batch)} == {
        a: 400.0,
        b: None,
        c: 200.0,
    }
    # No GTFS: OSM alone.
    only_osm = grid_distance_pt_any(_ctx(), {"osm": {a: 250.0}}, None)
    assert [r.value for r in batch_rows(only_osm)] == [250.0]


def test_horizon_override_is_shared() -> None:
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import IndicatorSettings
    from ghsci.storage.errors import UnresolvableConfigError
    from ghsci.testing import make_project_config

    score, distance = grid_access_slug("convenience"), grid_distance_slug("convenience")
    horizon = "accessibility_distance_m"

    def params(overrides: dict[str, Any]) -> dict[str, dict[str, Any]]:
        cfg = make_project_config(indicators=IndicatorSettings(overrides=overrides))
        return indicator_params_by_slug(cfg, [score, distance])

    assert params({score: {horizon: 2000.0}})[distance][horizon] == 2000.0
    # Vice versa, only when the score has none.
    assert params({distance: {horizon: 900.0}})[score][horizon] == 900.0
    both = params({score: {horizon: 900.0}, distance: {horizon: 900.0}})
    assert both[score][horizon] == both[distance][horizon] == 900.0
    # Two different horizons for one search are refused, naming both slugs.
    with pytest.raises(UnresolvableConfigError) as exc:
        params({score: {horizon: 2000.0}, distance: {horizon: 900.0}})
    assert score in str(exc.value) and distance in str(exc.value)


class _KeyRecorder(RunScopedArtifactCache):
    """Records every distinct ``(namespace, key)`` the run asks for, evicting
    nothing, so the count is the number of entries a FIFO cache would need."""

    def __init__(self) -> None:
        super().__init__(max_entries=10_000)
        self.keys: set[tuple[str, Hashable]] = set()

    def get_or_compute(
        self, namespace: str, key: Hashable, compute: Callable[[], _T]
    ) -> _T:
        self.keys.add((namespace, key))
        return super().get_or_compute(namespace, key, compute)


def _routed_set_keys(tmp_path: Path, methodology: str) -> set[tuple[str, Hashable]]:
    """One compute run of the full routed set: each destination's sample-point
    distance, grid score and grid distance, one shared input object per feature
    type (as the resolver hands them over)."""
    base = _inputs(tmp_path, [])
    by_type = {
        "poi": [_poi(370)],
        "open_space": [_feat("open_space", sg.box(600, -5, 650, 5))],
        "pt_stop": [_feat("pt_stop", sg.Point(700, 0))],
    }
    flags: dict[Any, float] = {}
    cache = _KeyRecorder()
    ctx = _ctx(methodology, cache)
    for dest in ROUTED:
        inputs = {
            **base,
            "destinations": by_type[dest.type_slug],
            "destination_flags": flags,
        }
        accessibility._distance_kernel(inputs, DistanceProducerParams(), dest, ctx)
        list(_accessibility_kernel(ctx, inputs, GridAccessibilityParams(), dest))
        list(_distance_kernel(ctx, inputs, GridDistanceParams(), dest))
    return cache.keys


@pytest.mark.parametrize("methodology", ["legacy_v0", "legacy_v4_16", "v1"])
def test_routed_set_fits_the_run_scoped_cache(tmp_path: Path, methodology: str) -> None:
    """FIFO eviction mid-run would repeat a destination's search. Every shared entry
    one routed compute run creates fits the phase cache's default bound."""
    keys = _routed_set_keys(tmp_path, methodology)
    max_entries = (
        inspect.signature(RunScopedArtifactCache).parameters["max_entries"].default
    )
    assert len(keys) <= max_entries, sorted(ns for ns, _ in keys)
