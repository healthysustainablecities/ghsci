"""Sample points are decoded, snapped and counted in bulk; each bulk form must
give exactly what the per-point form it replaced gave."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import shapely
import shapely.prepared
import shapely.wkb
from scipy.spatial import KDTree
from shapely.geometry import Point, Polygon

from ghsci.indicators.builtins._accessibility_core import _snap_points_to_nodes
from ghsci.indicators.builtins.accessibility import _load_sample_points

pytestmark = pytest.mark.unit


def _rows(points: list[Point]) -> list[SimpleNamespace]:
    rows = [
        SimpleNamespace(
            id=uuid4(),
            type_slug="sample_point",
            geometry_wkb_hex=shapely.to_wkb(p, hex=True),
        )
        for p in points
    ]
    rows.insert(
        3, SimpleNamespace(id=uuid4(), type_slug="grid_cell", geometry_wkb_hex="00")
    )
    return rows


def test_bulk_decode_matches_the_per_row_decode() -> None:
    rng = np.random.default_rng(4)
    rows = _rows([Point(xy) for xy in rng.uniform(-1e6, 1e6, size=(500, 2))])

    expected = [
        (row.id, shapely.wkb.loads(bytes.fromhex(row.geometry_wkb_hex)))
        for row in rows
        if row.type_slug == "sample_point"
    ]
    actual = _load_sample_points(rows)

    assert [i for i, _ in actual] == [i for i, _ in expected]
    assert all(
        shapely.equals_exact(a, e, tolerance=0)
        for (_, a), (_, e) in zip(actual, expected, strict=True)
    )


def test_bulk_snap_matches_the_per_point_snap() -> None:
    rng = np.random.default_rng(9)
    nodes = rng.uniform(0, 5_000, size=(3_000, 2))
    kdtree = KDTree(nodes)
    points = [Point(xy) for xy in rng.uniform(-200, 5_200, size=(4_000, 2))]
    points += [Point(xy) for xy in nodes[:50]]  # exactly on nodes

    _, expected = kdtree.query(np.array([(p.x, p.y) for p in points], dtype=float), k=1)

    assert _snap_points_to_nodes(kdtree, points) == [int(i) for i in expected]
    assert _snap_points_to_nodes(kdtree, []) == []


def _region_and_points() -> tuple[Polygon, np.ndarray]:
    rng = np.random.default_rng(12)
    angles = np.linspace(0, 2 * np.pi, 400, endpoint=False)
    region = Polygon(
        zip(
            500 + 300 * np.cos(angles) * (0.7 + 0.3 * np.sin(4 * angles)),
            500 + 250 * np.sin(angles),
            strict=True,
        )
    )
    points = np.vstack(
        [
            rng.uniform(0, 1_000, size=(5_000, 2)),
            shapely.get_coordinates(region.exterior)[:100],  # on the boundary: vertices
            shapely.get_coordinates(
                shapely.line_interpolate_point(
                    region.exterior, np.linspace(0, 1, 50), normalized=True
                )
            ),
        ]
    )
    return region, points


def test_vectorized_covers_count_matches_the_prepared_loop() -> None:
    """``urban_sample_point_count``: boundary points count (covers)."""
    region, xy = _region_and_points()
    prepared = shapely.prepared.prep(region)
    points = [Point(p) for p in xy]
    expected = sum(1 for p in points if prepared.covers(p))

    shapely.prepare(region)
    actual = int(
        np.count_nonzero(shapely.covers(region, np.asarray(points, dtype=object)))
    )

    assert actual == expected
    assert expected > sum(
        1 for p in points if prepared.contains(p)
    )  # boundary points exercised


def test_vectorized_contains_count_matches_the_prepared_loop() -> None:
    """``intersection_count``: boundary points do not count (contains)."""
    region, xy = _region_and_points()
    prepared = shapely.prepared.prep(region)
    expected = sum(1 for x, y in xy if prepared.contains(Point(float(x), float(y))))

    shapely.prepare(region)
    actual = int(np.count_nonzero(shapely.contains_xy(region, xy[:, 0], xy[:, 1])))

    assert actual == expected
