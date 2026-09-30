"""Scientific and architectural contracts for grid accessibility."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point, box

from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins._accessibility_core import (
    _EdgeIndex,
    connect_points_to_network,
    distance_from_network_location,
)
from ghsci.indicators.builtins.accessibility import DestinationField
from ghsci.indicators.builtins.grid_accessibility import (
    GRID_ACCESSIBILITY,
    GridAccessibilityParams,
    _accessibility_kernel,
    _derive_grid_origins,
    _GridRoutingContext,
)
from ghsci.indicators.methodology import resolve_methodology


def _feature(type_slug: str, geometry: object, **attributes: object) -> object:
    return SimpleNamespace(
        id=uuid4(),
        type_slug=type_slug,
        geometry_wkb_hex=shapely.to_wkb(geometry, hex=True),
        attributes_json=attributes,
    )


@pytest.mark.unit
def test_grid_origins_cover_zero_population_cells_and_ignore_population() -> None:
    region = _feature("region", box(0, 0, 2, 1))
    empty = _feature("grid_cell", box(0, 0, 1, 1), population_total=0.0)
    populated = _feature("grid_cell", box(1, 0, 2, 1), population_total=500.0)

    origins = _derive_grid_origins(
        [empty, populated], [region], network_crs="EPSG:4326"
    )

    assert [feature_id for feature_id, _point in origins] == [empty.id, populated.id]
    assert [(point.x, point.y) for _id, point in origins] == [
        pytest.approx((0.5, 0.5)),
        pytest.approx((1.5, 0.5)),
    ]


@pytest.mark.unit
def test_boundary_origin_is_inside_the_analysis_region() -> None:
    cell = _feature("grid_cell", box(0, 0, 2, 2))
    region_geometry = box(0, 0, 0.5, 0.5)
    region = _feature("region", region_geometry)

    ((_feature_id, point),) = _derive_grid_origins(
        [cell], [region], network_crs="EPSG:4326"
    )

    assert region_geometry.covers(point)


@pytest.mark.unit
def test_origin_connector_charges_off_network_and_along_edge_legs() -> None:
    edge = LineString([(0, 0), (10, 0)])
    edge_index = _EdgeIndex(
        tree=shapely.STRtree([edge]),
        geoms=[edge],
        endpoints=[(0, 1)],
        lengths=[10.0],
    )

    (location,) = connect_points_to_network(edge_index, [Point(4, 3)])
    distance = distance_from_network_location(location, {0: 20.0, 1: 12.0})

    assert location.connector_distance == pytest.approx(3.0)
    assert location.n1_distance == pytest.approx(4.0)
    assert location.n2_distance == pytest.approx(6.0)
    assert distance == pytest.approx(21.0)


@pytest.mark.unit
def test_grid_accessibility_specs_take_no_population_input() -> None:
    """No population input, ever: these are PURE accessibility scores and
    population weighting belongs to the regional rollups.

    ``sample_points`` is present but OPTIONAL — the methodology-v1 all-origins
    support scores every on-network sample point and aggregates to cells, while
    a project without that layer keeps the representative-point support. It is
    population-independent spatial support, not a population input, and being
    optional means it never gates schedulability."""
    for declaration in GRID_ACCESSIBILITY:
        score = indicator_registry.get_spec(declaration.result_slug)
        assert score.result_grain == "grid_cell"
        assert set(score.inputs) == {
            "network",
            "grid_cells",
            "regions",
            "destinations",
            "sample_points",
        }
        assert score.inputs["sample_points"].required is False
        assert not any("population" in alias for alias in score.inputs)


@pytest.mark.unit
def test_grid_search_radius_must_cover_the_access_threshold() -> None:
    with pytest.raises(ValueError, match="greater than or equal"):
        GridAccessibilityParams(
            accessibility_distance_m=400.0,
            threshold_m=500,
        )


@pytest.mark.unit
def test_fused_kernel_emits_one_score_for_every_grid_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ghsci.indicators.builtins.grid_accessibility as module

    origins = (
        (
            uuid4(),
            module.NetworkLocation(0, 1, 10.0, 90.0, 5.0),
        ),
        (
            uuid4(),
            module.NetworkLocation(2, 3, 10.0, 90.0, 5.0),
        ),
    )
    routing = _GridRoutingContext(
        rx_graph=object(),
        edge_index=object(),
        origins=origins,
        network_crs="EPSG:3857",
    )
    monkeypatch.setattr(module, "_prepare_grid_routing", lambda *_args: routing)
    distances = np.full(4, np.inf)
    distances[0] = 100.0
    monkeypatch.setattr(
        module,
        "nearest_destination_field",
        lambda **_kw: DestinationField(True, distances, {}),
    )
    declaration = next(item for item in GRID_ACCESSIBILITY if item.key == "convenience")

    rows = list(
        _accessibility_kernel(
            SimpleNamespace(
                methodology=resolve_methodology("legacy_v0"), shared_artifacts=None
            ),
            {"destinations": []},
            GridAccessibilityParams(),
            declaration,
        )
    )

    assert len(rows) == len(origins)
    assert rows[0].value == 100.0
    assert rows[1].value == 0.0
    assert rows[1].lineage_json == {"reason": "beyond_max_distance"}
