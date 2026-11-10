"""Grid-cell destination counts: a point belongs to one cell (ADR 0021)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import shapely
from shapely.geometry import box

from ghsci.indicators.builtins.city_profile import _grid_destinations
from ghsci.storage.interfaces.feature import PointFeatures

pytestmark = pytest.mark.unit


def _cell(geom):
    return SimpleNamespace(
        id=uuid4(),
        geometry_wkb_hex=shapely.to_wkb(geom, hex=True),
        attributes_json={},
    )


def _run(rule: str | None):
    cells = [_cell(box(0, 0, 1, 1)), _cell(box(1, 0, 2, 1))]
    pois = PointFeatures(
        ids=[uuid4()],
        ingestion_run_ids=[uuid4()],
        x=np.array([1.0]),
        y=np.array([0.5]),
        attributes={"category_id": ["park"]},
    )
    inputs = {
        "grid_cells": cells,
        "network": [
            SimpleNamespace(
                type_slug="network", attributes_json={"target_crs": "EPSG:4326"}
            )
        ],
        "destinations": pois,
    }
    methodology = None if rule is None else SimpleNamespace(grid_point_ownership=rule)
    ctx = SimpleNamespace(
        methodology=methodology, shared_artifacts=None, scenario_id=None
    )
    batch = _grid_destinations("park")(ctx, inputs, None)
    return dict(zip(batch.feature_ids, batch.values, strict=True)), cells


def test_point_on_shared_edge_counted_once() -> None:
    found, _ = _run("one_owner")
    assert sorted(found.values()) == [0, 1]


def test_legacy_predicates_keep_legacy_intersects() -> None:
    found, _ = _run("legacy_predicates")
    assert sorted(found.values()) == [1, 1]
