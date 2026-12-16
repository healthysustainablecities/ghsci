"""Tier 2 — a sample point is placed in a grid cell by the cell's exact box when the grid loader stamped one.

Legacy GHSCI gives a point the cell it falls in by ``ST_Intersects`` against its population grid's polygons, whose corners are
the lattice's own floats. ghsci stores each cell in EPSG:4326 and reprojects it back, which moves an edge by about a
millimetre in EPSG:5635: a point 0.7 mm inside a cell went to its neighbour. Here the stored footprints have crept 1.5 mm
south; the stamped boxes have not.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import networkx as nx
import pytest
import shapely
import shapely.geometry as sg

from ghsci.loaders.builtins.sample_point import (
    SamplePointLoader,
    SamplePointLoaderParams,
)
from ghsci.loaders.types import LoaderContext
from ghsci.spatial.cell_bounds import exact_cell_polygons
from ghsci.storage.ids import ConfigSnapshotId, DataSourceId, IngestionRunId, ProjectId
from tests.unit.test_sample_point_loader import (
    _make_grid_upstream,
    _make_network_upstream,
    _make_region_upstream,
)

pytestmark = pytest.mark.unit

EDGE_Y = 499.9993  # 0.7 mm below the edge between the cells below and above 500 m


def _graph() -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0.0, y=EDGE_Y)
    g.add_node(2, x=100.0, y=EDGE_Y)
    g.add_edge(1, 2, key=0)
    return g


def _grid(*, stamp: bool, creep_m: float = -1.5e-3) -> Any:
    upstream = _make_grid_upstream(num_cells=4)
    feats = []
    for feat in upstream.applied["features"]:
        exact = shapely.from_wkb(bytes.fromhex(feat.geometry_wkb_hex))
        crept = shapely.transform(exact, lambda xy: xy + [0.0, creep_m])
        attrs = dict(feat.attributes_json)
        if stamp:
            attrs["cell_bounds_m"] = list(exact.bounds)
            attrs["cell_bounds_crs"] = "EPSG:3857"
        feats.append(
            feat.model_copy(
                update={
                    "geometry_wkb_hex": shapely.to_wkb(crept, hex=True).upper(),
                    "attributes_json": attrs,
                }
            )
        )
    return upstream.model_copy(
        update={"applied": {**upstream.applied, "features": feats}}
    )


def _parent_refs(tmp_path: Path, grid: Any) -> set[str]:
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()), interval_m=30.0, grid_crs="EPSG:3857"
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(_graph(), tmp_path),
            "raster_grid": grid,
        },
    )
    by_id = {f.id: f.source_record_ref for f in grid.applied["features"]}
    assert batch.relationships
    return {by_id[r.parent_feature_id] for r in batch.relationships}


def test_the_points_go_where_legacys_polygon_puts_them_when_the_box_is_stamped(
    tmp_path: Path,
) -> None:
    assert _parent_refs(tmp_path, _grid(stamp=True)) == {"cell_0_0"}


def test_without_the_stamp_the_footprints_that_have_crept_send_them_to_the_neighbour(
    tmp_path: Path,
) -> None:
    assert _parent_refs(tmp_path, _grid(stamp=False)) == {"cell_0_1"}


def test_a_box_in_another_crs_or_missing_for_one_cell_is_not_used(
    tmp_path: Path,
) -> None:
    grid = _grid(stamp=True)
    other = [
        f.model_copy(
            update={
                "attributes_json": {
                    **f.attributes_json,
                    "cell_bounds_crs": "EPSG:32628",
                }
            }
        )
        for f in grid.applied["features"]
    ]
    assert _parent_refs(
        tmp_path,
        grid.model_copy(update={"applied": {**grid.applied, "features": other}}),
    ) == {"cell_0_1"}
    partial = list(grid.applied["features"])
    partial[0] = partial[0].model_copy(
        update={
            "attributes_json": {
                k: v
                for k, v in partial[0].attributes_json.items()
                if not k.startswith("cell_bounds")
            }
        }
    )
    assert _parent_refs(
        tmp_path,
        grid.model_copy(update={"applied": {**grid.applied, "features": partial}}),
    ) == {"cell_0_1"}


def test_the_shared_helper_returns_the_boxes_or_nothing() -> None:
    box = [0.0, 0.0, 100.0, 100.0]
    attrs = [{"cell_bounds_m": box, "cell_bounds_crs": "EPSG:3857"}] * 2
    polygons = exact_cell_polygons(attrs, "epsg:3857")
    assert polygons is not None and shapely.equals_exact(polygons[0], sg.box(*box), 0.0)
    assert exact_cell_polygons(attrs, "EPSG:32628") is None
    assert exact_cell_polygons([*attrs, {}], "EPSG:3857") is None
    assert exact_cell_polygons([], "EPSG:3857") is None
    assert exact_cell_polygons([None, None], "EPSG:3857") is None
