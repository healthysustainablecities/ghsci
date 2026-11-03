"""Methodology v1 all-origins grid accessibility: a cell's score is the mean
over its own on-network sample points, not a reading at one representative
point. legacy_v0 keeps the representative-point support bit-for-bit."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import shapely
import shapely.geometry as sg

from ghsci.indicators.builtins._accessibility_core import NetworkLocation
from ghsci.indicators.builtins.destinations import ROUTED, grid_access_slug
from ghsci.indicators.builtins.grid_accessibility import (
    GridAccessibilityParams,
    _covering_cell_index,
    _derive_street_origins,
    _GridRoutingContext,
    _score_rows,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.storage.interfaces.feature import PointFeatures

pytestmark = pytest.mark.unit

V1 = resolve_methodology("v1")
SPEC = ROUTED[0]


def _feature(type_slug: str, geom: object, **attrs: object) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        type_slug=type_slug,
        geometry_wkb_hex=shapely.to_wkb(geom, hex=True),
        attributes_json=attrs,
    )


def test_covering_index_includes_boundaries_and_breaks_ties_lowest() -> None:
    cells = np.array([sg.box(0, 0, 10, 10), sg.box(10, 0, 20, 10)], dtype=object)
    points = np.array(
        [sg.Point(5, 5), sg.Point(15, 5), sg.Point(10, 5), sg.Point(99, 99)],
        dtype=object,
    )
    assert list(_covering_cell_index(points, cells)) == [0, 1, 0, -1]


def test_street_origins_map_samples_to_cells_and_keep_empty_cells() -> None:
    region = _feature("region", sg.box(0, 0, 2, 1))
    left = _feature("grid_cell", sg.box(0, 0, 1, 1))
    right = _feature("grid_cell", sg.box(1, 0, 2, 1))
    # Two samples in the left cell, none in the right (sample points are stored
    # in the network CRS; here it equals the curated CRS so no reprojection).
    samples = [
        _feature("sample_point", sg.Point(0.2, 0.5)),
        _feature("sample_point", sg.Point(0.8, 0.5)),
        _feature("sample_point", sg.Point(5.0, 5.0)),  # outside every cell
    ]

    cell_ids, cell_index, points = _derive_street_origins(
        PointFeatures(
            ids=[s.id for s in samples],
            ingestion_run_ids=[None] * len(samples),
            x=np.array([0.2, 0.8, 5.0]),
            y=np.array([0.5, 0.5, 5.0]),
            attributes={},
        ),
        [left, right],
        [region],
        network_crs="EPSG:4326",
    )
    assert cell_ids == (left.id, right.id)  # the empty cell is still emitted
    assert cell_index == (0, 0)  # both samples land in the left cell
    assert len(points) == 2  # the outside sample is dropped


def test_a_project_without_sample_points_has_no_street_support() -> None:
    region = _feature("region", sg.box(0, 0, 1, 1))
    cell = _feature("grid_cell", sg.box(0, 0, 1, 1))
    assert _derive_street_origins([], [cell], [region], network_crs="EPSG:4326") is None


def _routing(origins, cell_ids, cell_index) -> _GridRoutingContext:
    return _GridRoutingContext(
        rx_graph=None,
        edge_index=None,
        origins=tuple(origins),
        network_crs="EPSG:3857",
        origin_support="street_samples",
        cell_ids=tuple(cell_ids),
        origin_cell_index=tuple(cell_index),
    )


def test_cell_value_is_the_mean_over_its_own_origins() -> None:
    cell_a, cell_b = uuid4(), uuid4()
    # Cell A: one origin 100 m from a destination (inside the 500 m threshold,
    # binary score 100) and one 900 m away (score 0) → mean 50.
    # Cell B: a single origin at 100 m → 100.
    origins = [
        (None, NetworkLocation(0, 1, 0.0, 10.0, 0.0)),
        (None, NetworkLocation(2, 3, 0.0, 10.0, 0.0)),
        (None, NetworkLocation(0, 1, 0.0, 10.0, 0.0)),
    ]
    node_distances = {0: 100.0, 1: 100.0, 2: 900.0, 3: 900.0}
    rows = list(
        _score_rows(
            _routing(origins, [cell_a, cell_b], [0, 0, 1]),
            node_distances,
            GridAccessibilityParams(),
            SPEC,
        )
    )
    by_id = {row.feature_id: row for row in rows}
    assert by_id[cell_a].value == pytest.approx(50.0)
    assert by_id[cell_a].lineage_json["origins"] == 2
    assert (
        by_id[cell_a].lineage_json["aggregation"] == "unweighted_mean_over_cell_origins"
    )
    assert by_id[cell_b].value == pytest.approx(100.0)


def test_population_never_enters_the_cell_score() -> None:
    """The same origins score identically regardless of any population
    attribute on the cells — pure accessibility, weighted only by the support."""
    cell = uuid4()
    origins = [(None, NetworkLocation(0, 1, 0.0, 10.0, 0.0))]
    rows = list(
        _score_rows(
            _routing(origins, [cell], [0]),
            {0: 100.0, 1: 100.0},
            GridAccessibilityParams(),
            SPEC,
        )
    )
    assert rows[0].value == pytest.approx(100.0)
    assert "population" not in rows[0].lineage_json


def test_unconnected_origins_are_excluded_not_scored_zero() -> None:
    cell = uuid4()
    origins = [
        (None, NetworkLocation(0, 1, 0.0, 10.0, 0.0)),
        (None, NetworkLocation(0, 1, 0.0, 10.0, 900.0, unconnected=True)),
    ]
    rows = list(
        _score_rows(
            _routing(origins, [cell], [0, 0]),
            {0: 100.0, 1: 100.0},
            GridAccessibilityParams(),
            SPEC,
        )
    )
    # One usable origin scoring 100 → the cell is 100, not 50.
    assert rows[0].value == pytest.approx(100.0)
    assert rows[0].lineage_json["origins"] == 1
    assert rows[0].lineage_json["origins_unconnected"] == 1


def test_a_cell_with_no_usable_origin_says_which_kind_of_nothing() -> None:
    empty, cut_off = uuid4(), uuid4()
    origins = [(None, NetworkLocation(0, 1, 0.0, 10.0, 900.0, unconnected=True))]
    rows = list(
        _score_rows(
            _routing(origins, [empty, cut_off], [1]),
            {0: 100.0},
            GridAccessibilityParams(),
            SPEC,
        )
    )
    by_id = {row.feature_id: row for row in rows}
    assert by_id[empty].value is None and by_id[cut_off].value is None
    assert by_id[empty].quality_flag == "null"
    assert by_id[empty].lineage_json["reason"] == "no_on_network_origins"
    assert by_id[cut_off].lineage_json["reason"] == "origin_unconnected"


def test_unreachable_origins_score_zero_within_their_cell() -> None:
    cell = uuid4()
    origins = [
        (None, NetworkLocation(0, 1, 0.0, 10.0, 0.0)),
        (None, NetworkLocation(9, 9, 0.0, 10.0, 0.0)),  # no node distance at all
    ]
    rows = list(
        _score_rows(
            _routing(origins, [cell], [0, 0]),
            {0: 100.0, 1: 100.0},
            GridAccessibilityParams(),
            SPEC,
        )
    )
    assert rows[0].value == pytest.approx(50.0)  # 100 and 0, both counted
    assert rows[0].lineage_json["origins"] == 2


def test_every_grid_spec_takes_sample_points_optionally() -> None:
    from ghsci.indicators import indicator_registry

    for declaration in ROUTED:
        spec = indicator_registry.get_spec(grid_access_slug(declaration.key))
        assert "sample_points" in spec.inputs
        assert spec.inputs["sample_points"].required is False


def test_a_category_absent_from_the_area_scores_each_cell_zero_and_does_not_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No destination of the category anywhere: the street-sample support has no
    feature id per origin (``None``), so the rows must be the cells', one each, as on
    every other path. Before, the kernel yielded one row per origin with
    ``feature_id=None`` and the result model refused it."""
    import ghsci.indicators.builtins.grid_accessibility as grid_accessibility

    cell_a, cell_b, cell_c = uuid4(), uuid4(), uuid4()
    origins = [
        (None, NetworkLocation(0, 1, 0.0, 10.0, 0.0)),
        (None, NetworkLocation(2, 3, 0.0, 10.0, 0.0)),
        (None, NetworkLocation(4, 5, 0.0, 0.0, 0.0, unconnected=True)),
    ]
    routing = _routing(origins, [cell_a, cell_b, cell_c], [0, 0, 1])
    monkeypatch.setattr(grid_accessibility, "_prepare_grid_routing", lambda *_: routing)
    monkeypatch.setattr(
        grid_accessibility,
        "nearest_destination_field",
        lambda **_: SimpleNamespace(found=False, stats=None),
    )
    rows = list(
        grid_accessibility._accessibility_kernel(
            SimpleNamespace(methodology=V1, shared_artifacts=None),
            {"destinations": []},
            GridAccessibilityParams(),
            SPEC,
        )
    )
    by_id = {row.feature_id: row for row in rows}
    assert set(by_id) == {cell_a, cell_b, cell_c}  # one row per cell, no None
    assert by_id[cell_a].value == 0.0  # two connected origins, none reaches anything
    assert by_id[cell_a].lineage_json["reason"] == "no_destination_in_aoi"
    assert by_id[cell_a].lineage_json["origins"] == 2
    # a cell whose only origin the network could not accept has no value, as ever
    assert by_id[cell_b].value is None
    assert by_id[cell_b].lineage_json["reason"] == "origin_unconnected"
    assert by_id[cell_c].value is None  # a cell with no origin at all
