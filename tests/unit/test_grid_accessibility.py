"""Scientific and architectural contracts for grid accessibility."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins._accessibility_core import (
    _EdgeIndex,
    connect_points_to_network,
    distance_from_network_location,
)
from ghsci.indicators.builtins.accessibility import DestinationField
from ghsci.indicators.builtins.destinations import ROUTED, grid_access_slug
from ghsci.indicators.builtins.grid_accessibility import (
    GridAccessibilityParams,
    _accessibility_kernel,
    _derive_grid_origins,
    _GridRoutingContext,
    _overlay_with_region,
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


def _canonical_like_cells(side: int = 40) -> Any:
    """100 m Mollweide squares, densified and reprojected to EPSG:4326 — the
    shape canonical grid cells take. On cells like these an overlay's output
    ring differs from its input ring in ways ``point_on_surface`` can see,
    which is what makes the parity test below able to fail."""
    import numpy as np
    from pyproj import Transformer

    to_4326 = Transformer.from_crs("ESRI:54009", "EPSG:4326", always_xy=True)
    cells = []
    for i in range(side):
        for j in range(side):
            square = shapely.segmentize(
                box(
                    -20_000 + 100 * i,
                    6_120_000 + 100 * j,
                    -19_900 + 100 * i,
                    6_120_100 + 100 * j,
                ),
                25.0,
            )
            xy = shapely.get_coordinates(square)
            lon, lat = to_4326.transform(xy[:, 0], xy[:, 1])
            cells.append(Polygon(zip(lon, lat, strict=True)))
    return np.asarray(cells, dtype=object)


def _star(centre: tuple[float, float], radius: float, vertices: int = 500) -> Polygon:
    import numpy as np

    x, y = centre
    angles = np.linspace(0, 2 * np.pi, vertices, endpoint=False)
    return Polygon(
        zip(
            x + radius * np.cos(angles) * (0.7 + 0.3 * np.sin(3 * angles)),
            y + 0.7 * radius * np.sin(angles),
            strict=True,
        )
    )


def _region_cases() -> list[tuple[str, Any, Any]]:
    import numpy as np

    cells = _canonical_like_cells()
    ((cx, cy),) = shapely.get_coordinates(shapely.centroid(shapely.union_all(cells)))
    xmin, ymin, xmax, ymax = shapely.total_bounds(cells)
    width, height = xmax - xmin, ymax - ymin
    radius = width / 2.2
    star = _star((cx, cy), radius)
    hole = box(cx - radius / 8, cy - radius / 10, cx + radius / 8, cy + radius / 10)
    squares = np.asarray(
        [box(x, y, x + 1, y + 1) for x in range(30) for y in range(30)], dtype=object
    )
    return [
        ("concave region", cells, star),
        ("region with a hole", cells, Polygon(star.exterior, [hole.exterior])),
        (
            "multipolygon region",
            cells,
            MultiPolygon(
                [
                    _star((cx, cy), radius / 3),
                    box(
                        xmin + 0.08 * width,
                        ymin + 0.08 * height,
                        xmin + 0.3 * width,
                        ymin + 0.3 * height,
                    ),
                ]
            ),
        ),
        # Region edges running exactly along cell edges, and region vertices
        # sitting in the middle of cell edges: the boundary TOUCHES interior
        # cells without crossing them, which is where a shortcut would slip.
        ("region along cell edges", squares, box(3, 4, 21, 25)),
        (
            "region vertices on cell edges",
            squares,
            Polygon([(5, 5), (5.5, 5), (20, 5), (20, 18), (12.5, 18), (5, 18)]),
        ),
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    "name,cells,region",
    _region_cases(),
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_region_overlay_is_the_full_overlay_bit_for_bit(
    name: str, cells: Any, region: Any
) -> None:
    """``_overlay_with_region`` skips the region overlay for cells the region
    contains properly. Origins are read off the overlay with
    ``point_on_surface``, so the shortcut is only acceptable if it reproduces
    the full overlay exactly, not approximately."""
    import numpy as np

    assert region.is_valid, name
    full = shapely.intersection(cells, region)
    fast = _overlay_with_region(cells, region)

    assert np.array_equal(shapely.is_empty(fast), shapely.is_empty(full)), name
    kept = ~shapely.is_empty(full)
    assert np.array_equal(
        shapely.get_coordinates(shapely.point_on_surface(fast[kept])),
        shapely.get_coordinates(shapely.point_on_surface(full[kept])),
    ), name
    # The case must exercise every branch: cells inside, crossing and outside.
    inside = shapely.contains_properly(region, cells)
    assert inside.any() and (kept & ~inside).any() and (~kept).any(), name


@pytest.mark.unit
def test_region_overlay_parity_can_see_the_raw_cell_shortcut() -> None:
    """Returning an interior cell as it is, instead of overlaying it, looks
    equivalent and is not: it moved 5,039 London origins by ~1e-16 degrees.
    The parity test above is only a guard if its fixture shows that drift."""
    import numpy as np

    _name, cells, region = _region_cases()[0]
    inside = shapely.contains_properly(region, cells)
    full = shapely.intersection(cells[inside], region)

    assert not np.array_equal(
        shapely.get_coordinates(shapely.point_on_surface(cells[inside])),
        shapely.get_coordinates(shapely.point_on_surface(full)),
    )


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
    for declaration in ROUTED:
        score = indicator_registry.get_spec(grid_access_slug(declaration.key))
        assert score.result_grain == "grid_cell"
        assert set(score.inputs) == {
            "network",
            "grid_cells",
            "regions",
            "destinations",
            "sample_points",
            # only a destination that requires an observation reads it
            *(["destination_flags"] if declaration.required_observation else []),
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
    declaration = next(d for d in ROUTED if d.key == "convenience")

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
