"""The density pass maps nodes to grid cells with one query per tree instead of
one per cell. It must build exactly what the per-cell loop built: the same
node -> cell map ("first cell wins" on shared boundaries), the same per-cell
population and intersection densities, after the same reprojection.

The loop is kept below as the oracle. A cell without a population value still
maps its nodes (its population density is NaN, "unknown"), so intersection
density never depends on whether the population of a cell is known."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rustworkx as rx
import shapely
import shapely.geometry
import shapely.wkb
from scipy.spatial import KDTree

import ghsci.indicators.builtins.accessibility as acc
from ghsci.spatial.geo import reproject, reproject_many

pytestmark = pytest.mark.unit

GRID_CRS = "EPSG:4326"
NETWORK_CRS = "EPSG:32630"


def _node_attrs_loop(
    rx_graph: Any,
    kdtree: Any,
    grid_cells: list[Any],
    cell_pop: dict[Any, float],
    intersection_pts: Any,
) -> tuple[dict[int, list[Any]], dict[Any, float], dict[Any, float]]:
    from shapely.strtree import STRtree

    node_to_cells: dict[int, list[Any]] = {}
    cell_pop_per_sqkm: dict[Any, float] = {}
    cell_int_per_sqkm: dict[Any, float] = {}
    node_indices = list(rx_graph.node_indices())
    node_points = [shapely.geometry.Point(*kdtree.data[idx]) for idx in node_indices]
    node_tree = STRtree(node_points)
    intersection_geoms = [shapely.geometry.Point(x, y) for x, y in intersection_pts]
    intersection_tree = STRtree(intersection_geoms)

    for feat in grid_cells:
        if getattr(feat, "type_slug", None) != "grid_cell":
            continue
        cell_id = feat.id
        pop = cell_pop.get(cell_id)
        polygon = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        polygon = reproject(polygon, src_crs=GRID_CRS, dst_crs=NETWORK_CRS)
        candidate_idxs = node_tree.query(polygon, predicate="intersects")
        in_cell_node_idxs = [
            node_indices[int(ci)]
            for ci in candidate_idxs
            if polygon.covers(node_points[int(ci)])
        ]
        attrs = getattr(feat, "attributes_json", None) or {}
        area_km2 = attrs.get("area_km2")
        if area_km2 and area_km2 > 0:
            cell_pop_per_sqkm[cell_id] = math.nan if pop is None else pop / area_km2
            in_cell_int_count = len(
                intersection_tree.query(polygon, predicate="contains")
            )
            cell_int_per_sqkm[cell_id] = in_cell_int_count / area_km2
        if not in_cell_node_idxs:
            continue
        for nidx in in_cell_node_idxs:
            if int(nidx) not in node_to_cells:
                node_to_cells[int(nidx)] = [cell_id]
    return node_to_cells, cell_pop_per_sqkm, cell_int_per_sqkm


def _fixture(seed: int) -> SimpleNamespace:
    """A lon/lat grid over London projected to UTM, with nodes and
    intersections ON the projected cell corners and edges (where "first cell
    wins" and boundary-exclusive counting decide), cells without population or
    without a usable area, and a row that is not a grid cell."""
    rng = np.random.default_rng(seed)
    step, side = 0.002, 12
    corners = np.array(
        [
            (-0.12 + i * step, 51.50 + j * step)
            for i in range(side + 1)
            for j in range(side + 1)
        ]
    )
    grid_cells, cell_pop = [], {}
    for k, (x, y) in enumerate(
        (-0.12 + i * step, 51.50 + j * step) for i in range(side) for j in range(side)
    ):
        cell = SimpleNamespace(
            id=uuid4(),
            type_slug="grid_cell",
            geometry_wkb_hex=shapely.to_wkb(
                shapely.box(x, y, x + step, y + step), hex=True
            ),
            attributes_json={"area_km2": [0.031, 0, None, 0.0309][k % 4]},
        )
        grid_cells.append(cell)
        if k % 7:
            cell_pop[cell.id] = float(rng.uniform(0, 900))
    grid_cells.insert(5, SimpleNamespace(id=uuid4(), type_slug="poi"))
    on_grid = shapely.get_coordinates(
        reproject_many(shapely.points(corners), src_crs=GRID_CRS, dst_crs=NETWORK_CRS)
    )
    midpoints = (on_grid[:-1] + on_grid[1:]) / 2  # mostly on shared edges
    lo, hi = on_grid.min(axis=0), on_grid.max(axis=0)
    nodes = np.vstack([on_grid, midpoints, rng.uniform(lo, hi, size=(600, 2))])
    graph = rx.PyGraph()
    graph.add_nodes_from(range(len(nodes)))
    return SimpleNamespace(
        rx_graph=graph,
        kdtree=KDTree(nodes),
        grid_cells=grid_cells,
        cell_pop=cell_pop,
        intersection_pts=np.vstack([on_grid[::3], rng.uniform(lo, hi, size=(300, 2))]),
    )


@pytest.mark.parametrize("seed", [1, 2])
def test_bulk_map_and_densities_match_the_per_cell_loop(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _fixture(seed)
    monkeypatch.setattr(acc, "_intersection_points", lambda **_kw: f.intersection_pts)

    expected = _node_attrs_loop(
        f.rx_graph, f.kdtree, f.grid_cells, f.cell_pop, f.intersection_pts
    )
    actual = acc._build_density_node_attrs(
        rx_graph=f.rx_graph,
        kdtree=f.kdtree,
        grid_cells=f.grid_cells,
        cell_pop=f.cell_pop,
        grid_cells_crs=GRID_CRS,
        network_crs=NETWORK_CRS,
        intersection_count_tolerance_m=None,
        graph=None,
    )

    def comparable(built: Any) -> Any:
        node_to_cells, pop_density, int_density = built
        return (
            node_to_cells,
            {
                cell: None if math.isnan(value) else value
                for cell, value in pop_density.items()
            },
            int_density,
        )

    assert comparable(actual) == comparable(expected)
    node_to_cells, cell_pop_per_sqkm, cell_int_per_sqkm = expected
    assert len(cell_pop_per_sqkm) < len(f.grid_cells) - 1, "some cells lack an area"
    unknown = [c for c, v in cell_pop_per_sqkm.items() if math.isnan(v)]
    assert unknown, "some cells with an area have no population"
    assert all(c in cell_int_per_sqkm for c in unknown)
    assert any(cell_int_per_sqkm.values()) and not all(cell_int_per_sqkm.values())


def test_the_fixture_puts_nodes_on_shared_boundaries() -> None:
    """The parity test is only as good as its fixture: nodes that two or more
    projected cells cover, and intersection points on a cell boundary."""
    f = _fixture(1)
    polygons = reproject_many(
        shapely.from_wkb(
            [c.geometry_wkb_hex for c in f.grid_cells if c.type_slug == "grid_cell"]
        ),
        src_crs=GRID_CRS,
        dst_crs=NETWORK_CRS,
    )
    nodes = shapely.points(f.kdtree.data)
    covering = shapely.covers(polygons[:, None], nodes[None, :]).sum(axis=0)
    assert (covering >= 2).sum() > 10
    points = shapely.points(f.intersection_pts)
    assert shapely.touches(polygons[:, None], points[None, :]).any(axis=0).sum() > 10
