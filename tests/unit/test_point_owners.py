"""A point on a boundary has one owner, drawn without reading ids or input order."""

from __future__ import annotations

import numpy as np
import pytest
import shapely
from shapely.geometry import box

from ghsci.indicators.builtins._spatial_ops import one_owner, point_owners

pytestmark = pytest.mark.unit

A, B = box(0, 0, 1, 1), box(1, 0, 2, 1)
EDGE = np.column_stack([np.ones(200), np.linspace(0.001, 0.999, 200)])


def _assigned(polygons: list) -> list:
    owner = one_owner(EDGE, np.array(polygons))
    return [shapely.to_wkb(polygons[i]) for i in owner]


def test_tie_break_ignores_ids_and_order() -> None:
    assert _assigned([A, B]) == _assigned([B, A])


def test_tie_break_is_balanced() -> None:
    owner = one_owner(EDGE, np.array([A, B]))
    assert 70 <= int((owner == 0).sum()) <= 130
    assert 70 <= int((owner == 1).sum()) <= 130


def test_tie_break_is_reproducible() -> None:
    polygons = np.array([A, B])
    assert np.array_equal(one_owner(EDGE, polygons), one_owner(EDGE, polygons))


def test_interior_point_has_one_owner() -> None:
    xy = np.array([[0.5, 0.5], [5.0, 5.0]])
    assert one_owner(xy, np.array([A, B])).tolist() == [0, -1]


def test_point_owners_counts_overlap_in_both() -> None:
    polygons = np.array([box(0, 0, 2, 2), box(1, 1, 3, 3)])
    pairs = point_owners(np.array([[1.5, 1.5]]), polygons)
    assert pairs.tolist() == [[0, 0], [0, 1]]


def test_corner_of_four_goes_to_one() -> None:
    polygons = np.array(
        [box(0, 0, 1, 1), box(1, 0, 2, 1), box(0, 1, 1, 2), box(1, 1, 2, 2)]
    )
    pairs = point_owners(np.array([[1.0, 1.0]]), polygons)
    assert len(pairs) == 1


def test_points_in_no_polygon_have_no_owner() -> None:
    xy = np.array([[5.0, 5.0], [6.0, 6.0]])
    assert one_owner(xy, np.array([A, B])).tolist() == [-1, -1]
    assert point_owners(xy, np.array([A, B])).tolist() == []
