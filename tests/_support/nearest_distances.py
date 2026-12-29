"""Nearest-destination distances as a mapping, for tests that look nodes up by index."""

from __future__ import annotations

from typing import Any

import numpy as np
import shapely.geometry

from ghsci.indicators.builtins._accessibility_core import (
    _EdgeIndex,
    nearest_destination_distances,
)


def batch_nearest_distance(
    *,
    rx_graph: Any,
    edge_index: _EdgeIndex,
    destinations: list[shapely.geometry.Point],
    max_distance_m: float,
    policy: Any = None,
) -> dict[int, float]:
    """``{node: distance}`` for every node within reach of a destination: the
    mapping form of :func:`nearest_destination_distances`, for callers that look
    nodes up one at a time."""
    return reached_distances(
        nearest_destination_distances(
            rx_graph=rx_graph,
            edge_index=edge_index,
            destinations=destinations,
            max_distance_m=max_distance_m,
            policy=policy,
        )
    )


def reached_distances(distances: Any) -> dict[int, float]:
    """``{node: distance}`` for the finite entries of a per-node distance array."""

    reached = np.flatnonzero(np.isfinite(distances))
    return dict(zip(reached.tolist(), distances[reached].tolist(), strict=True))
