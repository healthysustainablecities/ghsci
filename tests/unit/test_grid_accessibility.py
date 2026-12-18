"""Scientific and architectural contracts for grid accessibility."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Hashable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar

import pytest
import shapely.geometry as sg

import ghsci.indicators.builtins.accessibility as accessibility
from ghsci.indicators import indicator_registry
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators.builtins.accessibility import DistanceProducerParams
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    distance_slug,
    grid_access_slug,
)
from ghsci.indicators.builtins.grid_accessibility import (
    GridAccessibilityParams,
    _accessibility_kernel,
)
from ghsci.indicators.methodology import resolve_methodology
from tests.unit.test_accessibility_producers import (
    _crs4326_line_graph,
    _feat,
    _network_sentinel,
    _points,
)

_T = TypeVar("_T")


@pytest.mark.unit
def test_grid_accessibility_specs_take_no_population_input() -> None:
    """No population input, ever: these are PURE accessibility scores and
    population weighting belongs to the regional rollups.

    ``sample_points`` (and ``sample_point_cells``, each point's stored square) are
    present but OPTIONAL — a cell's score is the mean of the scores of its sample
    points. It is population-independent spatial support, not
    a population input, and being optional means it never gates schedulability."""
    for declaration in ROUTED:
        score = indicator_registry.get_spec(grid_access_slug(declaration.key))
        assert score.result_grain == "grid_cell"
        assert set(score.inputs) == {
            "network",
            "grid_cells",
            "destinations",
            "sample_points",
            "sample_point_cells",
            # only a destination that requires an observation reads it
            *(["destination_flags"] if declaration.required_observation else []),
        }
        assert score.inputs["sample_points"].required is False
        assert score.inputs["sample_point_cells"].required is False
        assert not any("population" in alias for alias in score.inputs)


@pytest.mark.unit
def test_grid_search_radius_must_cover_the_access_threshold() -> None:
    with pytest.raises(ValueError, match="greater than or equal"):
        GridAccessibilityParams(
            accessibility_distance_m=400.0,
            threshold_m=500,
        )


@pytest.mark.unit
def test_horizon_override_is_shared_with_the_sample_point_distance() -> None:
    """The grid score and the sample-point distance share one search, and a view
    scores the stored distances: one horizon for both."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import IndicatorSettings
    from ghsci.storage.errors import UnresolvableConfigError
    from ghsci.testing import make_project_config

    score, distance = grid_access_slug("convenience"), distance_slug("convenience")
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


@pytest.mark.unit
@pytest.mark.parametrize("methodology", ["legacy_v0", "legacy_v4_16"])
def test_routed_set_fits_the_run_scoped_cache(tmp_path: Path, methodology: str) -> None:
    """FIFO eviction mid-run would repeat a destination's search. Every shared entry
    one routed compute run (each destination's sample-point distance and grid
    score) creates fits the phase cache's default bound."""
    graph = _crs4326_line_graph([(x, 100.0) for x in range(0, 1000, 100)] + [(1000, 0)])
    base = {
        "network": [_network_sentinel(graph, tmp_path)],
        "grid_cells": [
            _feat("grid_cell", sg.box(0, -10, 100, 10)),
            _feat("grid_cell", sg.box(900, -10, 1000, 10)),
        ],
        "sample_points": _points(
            [
                _feat("sample_point", sg.Point(x, 0), attrs={"n1": n1, "n2": n2})
                for x, n1, n2 in [(50, "1", "2"), (950, "10", "11")]
            ]
        ),
    }
    by_type = {
        "poi": [_feat("poi", sg.Point(370, 0), attrs={"category_id": "convenience"})],
        "open_space": [_feat("open_space", sg.box(600, -5, 650, 5))],
        "pt_stop": [_feat("pt_stop", sg.Point(700, 0))],
    }
    cache = _KeyRecorder()
    ctx = SimpleNamespace(
        methodology=resolve_methodology(methodology), shared_artifacts=cache
    )
    for dest in ROUTED:
        inputs = {
            **base,
            "destinations": by_type[dest.type_slug],
            "destination_flags": {},
        }
        accessibility._distance_kernel(inputs, DistanceProducerParams(), dest, ctx)
        list(_accessibility_kernel(ctx, inputs, GridAccessibilityParams(), dest))
    max_entries = (
        inspect.signature(RunScopedArtifactCache).parameters["max_entries"].default
    )
    assert len(cache.keys) <= max_entries, sorted(ns for ns, _ in cache.keys)
