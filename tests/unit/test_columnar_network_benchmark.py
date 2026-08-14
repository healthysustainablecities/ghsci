"""Focused invariants for the disposable columnar network benchmark."""

from __future__ import annotations

import geopandas as gpd
from shapely.geometry import LineString

from scripts.benchmark_columnar_simplifier_prototype import _street_counts


def test_columnar_street_counts_match_physical_multiedge_semantics() -> None:
    # Two parallel physical streets between 1 and 2, one street between 2 and
    # 3, and one bidirectional self-loop at 1. Each physical street has two
    # directed rows. A self-loop contributes two incidences to its node.
    endpoints = [
        (1, 2),
        (2, 1),
        (1, 2),
        (2, 1),
        (2, 3),
        (3, 2),
        (1, 1),
        (1, 1),
    ]
    edges = gpd.GeoDataFrame(
        {"u": [u for u, _ in endpoints], "v": [v for _, v in endpoints]},
        geometry=[LineString([(0, 0), (1, 1)]) for _ in endpoints],
        crs="EPSG:4326",
    )

    assert _street_counts(edges).to_dict() == {1: 4, 2: 3, 3: 1}
