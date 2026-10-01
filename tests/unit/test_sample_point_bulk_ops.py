"""Sample points are read as columns and snapped and counted in bulk; each
bulk form must give exactly what the per-point form it replaced gave."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely
import shapely.prepared
import shapely.wkb
from scipy.spatial import KDTree
from shapely.geometry import Point, Polygon

from ghsci.indicators._input_resolver import point_features_of
from ghsci.indicators.builtins.accessibility import _map_sample_points_to_nodes
from ghsci.storage.interfaces.feature import PointFeatures

pytestmark = pytest.mark.unit


def test_point_columns_of_rows_match_the_per_row_decode() -> None:
    """Coordinates as the WKB decodes them; each attribute as the text a dict
    lookup would turn into the same ``str``/``float`` — and a JSON null apart
    from an absent key."""
    rng = np.random.default_rng(4)
    attributes = [
        {"n1": "101", "n2": "202", "n1_distance": 12.5, "n2_distance": 1e-07},
        {"n1": 7, "n2": "8", "n1_distance": 3},
        {"n2": "9"},
        {"n1": None, "n2": "5", "n1_distance": 0.30000000000000004},
    ]
    rows = [
        SimpleNamespace(
            id=uuid4(),
            ingestion_run_id=uuid4(),
            geometry_wkb_hex=shapely.to_wkb(Point(xy), hex=True),
            attributes_json=attrs,
        )
        for xy, attrs in zip(
            rng.uniform(-1e6, 1e6, size=(4, 2)), attributes, strict=True
        )
    ]
    keys = ("n1", "n2", "n1_distance", "n2_distance")

    points = point_features_of(rows, keys)

    decoded = [shapely.wkb.loads(bytes.fromhex(r.geometry_wkb_hex)) for r in rows]
    assert points.ids == [r.id for r in rows]
    assert points.x.tolist() == [p.x for p in decoded]
    assert points.y.tolist() == [p.y for p in decoded]
    for key in keys:
        for text, attrs in zip(points.attributes[key], attributes, strict=True):
            if key not in attrs:
                assert text is None
            elif attrs[key] is None:
                assert text == "null"
            elif key.endswith("distance"):
                assert float(text) == float(attrs[key])  # type: ignore[arg-type]
            else:
                assert text == str(attrs[key])  # the node-id match


def test_bulk_snap_matches_the_per_point_snap() -> None:
    rng = np.random.default_rng(9)
    nodes = rng.uniform(0, 5_000, size=(3_000, 2))
    kdtree = KDTree(nodes)
    xy = np.vstack([rng.uniform(-200, 5_200, size=(4_000, 2)), nodes[:50]])
    ids = [uuid4() for _ in range(len(xy))]
    points = PointFeatures(
        ids=ids, ingestion_run_ids=ids, x=xy[:, 0], y=xy[:, 1], attributes={}
    )

    _, expected = kdtree.query(xy, k=1)

    assert _map_sample_points_to_nodes(kdtree, points) == list(
        zip(ids, (int(i) for i in expected), strict=True)
    )
    empty = PointFeatures(
        ids=[], ingestion_run_ids=[], x=xy[:0, 0], y=xy[:0, 1], attributes={}
    )
    assert _map_sample_points_to_nodes(kdtree, empty) == []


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


def _endpoints_from_rows(rows: list[Any], nid_to_idx: dict[Any, int]) -> dict[Any, Any]:
    """The dict-walking loader the column loader replaced (oracle; legacy_v0)."""
    from ghsci.indicators.builtins._accessibility_core import _SPEndpoints

    idx_by_str = {str(nid): idx for nid, idx in nid_to_idx.items()}
    out = {}
    for feat in rows:
        attrs = feat.attributes_json or {}
        if "n1" not in attrs or "n2" not in attrs:
            continue
        out[feat.id] = _SPEndpoints(
            n1_idx=idx_by_str.get(str(attrs["n1"])),
            n2_idx=idx_by_str.get(str(attrs["n2"])),
            n1_distance=float(attrs.get("n1_distance", 0.0)),
            n2_distance=float(attrs.get("n2_distance", 0.0)),
        )
    return out


def test_endpoints_from_columns_match_the_dict_walk() -> None:
    """Missing keys, a null node id, numeric and string node ids, numeric and
    string offsets, missing offsets — the same endpoints either way."""
    from ghsci.indicators.builtins._accessibility_config import SAMPLE_POINT_KEYS
    from ghsci.indicators.builtins.accessibility import _load_sample_point_endpoints

    nid_to_idx: dict[Any, int] = {101: 0, 202: 1, "303": 2, 404: 3}
    attributes: list[dict[str, Any]] = [
        {"n1": "101", "n2": "202", "n1_distance": 12.5, "n2_distance": 1e-07},
        {"n1": 101, "n2": 404, "n1_distance": "3.25"},
        {"n1": "303", "n2": None, "n2_distance": 0.30000000000000004},
        {"n1": "999", "n2": "202", "n1_distance": 0, "n2_distance": 7},
        {"n2": "202", "n2_distance": 1.0},
        {"n1": "101"},
        {},
    ]
    rows = [
        SimpleNamespace(
            id=uuid4(),
            ingestion_run_id=uuid4(),
            geometry_wkb_hex=shapely.to_wkb(Point(i, i), hex=True),
            attributes_json=attrs,
        )
        for i, attrs in enumerate(attributes)
    ]

    expected = _endpoints_from_rows(rows, nid_to_idx)
    actual = _load_sample_point_endpoints(
        point_features_of(rows, SAMPLE_POINT_KEYS), nid_to_idx
    )

    assert list(actual.items()) == list(expected.items())
    assert len(expected) == 4
