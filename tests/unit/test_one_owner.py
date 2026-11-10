"""A point on a boundary has one owner, drawn without reading ids or input order."""

from __future__ import annotations

import numpy as np
import pytest
import shapely
from shapely.geometry import box

from ghsci.indicators.builtins._spatial_ops import one_owner, owned_counts

pytestmark = pytest.mark.unit

A, B = box(0, 0, 1, 1), box(1, 0, 2, 1)
EDGE = np.column_stack([np.ones(200), np.linspace(0.001, 0.999, 200)])


def _assigned(polygons: list) -> list:
    owner = one_owner(EDGE, np.array(polygons))
    return [shapely.to_wkb(polygons[i]) for i in owner]


def test_tie_break_ignores_ids_and_order() -> None:
    assert _assigned([A, B]) == _assigned([B, A])


def _rewritten(polygon: shapely.Polygon, start: int, reverse: bool) -> shapely.Polygon:
    """The same square with its ring started elsewhere and/or run the other way."""
    ring = list(polygon.exterior.coords)[:-1]
    ring = ring[start:] + ring[:start]
    return shapely.Polygon(ring[::-1] if reverse else ring)


def test_tie_break_ignores_ring_start_and_direction() -> None:
    """Equal shapes written differently (ring start, direction) draw the same owners."""
    for row in range(6):
        left, right = box(0, row, 1, row + 1), box(1, row, 2, row + 1)
        xy = np.column_stack([np.ones(200), np.linspace(row + 0.001, row + 0.999, 200)])
        canonical = one_owner(xy, np.array([left, right]))
        for start in range(4):
            for reverse in (False, True):
                alt = _rewritten(left, start, reverse)
                assert np.array_equal(
                    one_owner(xy, np.array([alt, right])), canonical
                ), (row, start, reverse)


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


def test_owned_counts() -> None:
    """Each point once, in the polygon :func:`one_owner` draws; none outside."""
    polygons = np.array(
        [box(0, 0, 1, 1), box(1, 0, 2, 1), box(0, 1, 1, 2), box(1, 1, 2, 2)]
    )
    xy = np.array([[1.0, 1.0], [0.5, 0.5], [1.5, 1.5], [1.0, 0.5], [9.0, 9.0]])
    counts = owned_counts(xy, polygons)
    assert counts.dtype == np.int64
    assert int(counts.sum()) == 4
    owner = one_owner(xy, polygons)
    assert counts.tolist() == np.bincount(owner[owner >= 0], minlength=4).tolist()
    assert owned_counts(np.empty((0, 2)), polygons).tolist() == [0, 0, 0, 0]


def test_points_in_no_polygon_have_no_owner() -> None:
    xy = np.array([[5.0, 5.0], [6.0, 6.0]])
    assert one_owner(xy, np.array([A, B])).tolist() == [-1, -1]


def _key_wkb(polygon: object) -> bytes:
    return shapely.to_wkb(shapely.normalize(polygon), byte_order=1)


def _reference_owner(xy: np.ndarray, polygons: list) -> np.ndarray:
    """The straightforward version: every point, its covering polygons, a loop."""
    from hashlib import blake2b

    out = np.full(len(xy), -1, dtype=np.intp)
    for n, (x, y) in enumerate(xy):
        point = shapely.Point(x, y)
        found = [i for i, p in enumerate(polygons) if p.covers(point)]
        if len(found) == 1:
            out[n] = found[0]
        elif found:
            keyed = {
                i: (
                    blake2b(_key_wkb(polygons[i]), digest_size=8).digest(),
                    _key_wkb(polygons[i]),
                )
                for i in found
            }
            found.sort(key=keyed.__getitem__)
            draw = blake2b(
                np.asarray([x + 0.0, y + 0.0], "<f8").tobytes(),
                key=b"ghsci/adr-0021/point-tie",
                digest_size=8,
            ).digest()
            out[n] = found[int.from_bytes(draw, "little") % len(found)]
    return out


def test_100k_points_on_a_grid_match_the_loop_reference() -> None:
    cells = [box(i, j, i + 1, j + 1) for i in range(10) for j in range(10)]
    rng = np.random.default_rng(7)
    xy = rng.uniform(0.0, 10.0, size=(100_000, 2))
    xy[:2_000] = np.round(xy[:2_000])  # some on cell corners and edges
    xy[2_000:4_000, 0] = np.round(xy[2_000:4_000, 0])
    got = one_owner(xy, np.array(cells))
    assert np.array_equal(got, _reference_owner(xy, cells))
