"""Tier 2 — the sample-point rules legacy GHSCI applies to origins.

``legacy_v4_16`` keeps trunk roads out of the origins (``exclude_highways``), rounds
each origin's distances to its two end nodes to whole metres (``integer_offsets``)
and drops coincident junction points. These tests pin what each does on a small
network, that the first never reorders the dedup, that a network without way kinds
is refused, and that an unset rule leaves the loader's parameters as they were.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import networkx as nx
import pytest
import shapely.wkb

from ghsci.loaders.builtins.sample_point import (
    SamplePointLoader,
    SamplePointLoaderParams,
)
from ghsci.loaders.types import LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from tests.unit.test_sample_point_loader import (
    _make_grid_upstream,
    _make_network_upstream,
    _make_region_upstream,
)

pytestmark = pytest.mark.unit


def _star(highways: list[Any]) -> nx.MultiDiGraph:
    """Node 1 at the origin and one 60 m street to each of the nodes 2, 3, 4, ...
    (in that order, so that is the walk order), the n-th of the given kind."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0, y=0)
    for i, kind in enumerate(highways):
        x, y = [(60, 0), (0, 60), (-60, 0), (0, -60)][i]
        g.add_node(i + 2, x=x, y=y)
        g.add_edge(1, i + 2, key=0, highway=kind)
    return g


def _walk(
    tmp_path: Path,
    graph: nx.MultiDiGraph,
    *,
    highway_column: bool = True,
    **params: Any,
) -> list[tuple[Any, dict[str, Any]]]:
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
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            grid_crs="EPSG:3857",
            **params,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path, highway=highway_column),
            "raster_grid": _make_grid_upstream(num_cells=4),
        },
    )
    return [
        (shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)), f.attributes_json)
        for f in batch.features
    ]


# ---------------------------------------------------------------------------
# Parameters
# ---------------------------------------------------------------------------


def test_unset_rules_leave_the_loader_parameters_as_they_were() -> None:
    """The stored parameters and the fingerprint are inputs of the ingestion key, so
    a project that sets neither rule must not see either name in its dump."""
    plain = SamplePointLoaderParams(feature_type_id=str(uuid4()), grid_crs="EPSG:4326")
    assert "exclude_highways" not in plain.model_dump()
    assert "integer_offsets" not in plain.model_dump()
    assert "exclude_highways" not in plain.model_dump(mode="json")

    ruled = SamplePointLoaderParams(
        feature_type_id=str(uuid4()),
        grid_crs="EPSG:4326",
        exclude_highways=["trunk"],  # type: ignore[arg-type]  # a list, as the resolver passes
        integer_offsets=True,
    )
    dumped = ruled.model_dump(mode="json")
    assert dumped["exclude_highways"] == ["trunk"]
    assert dumped["integer_offsets"] is True
    assert SamplePointLoaderParams.model_validate(dumped) == ruled


# ---------------------------------------------------------------------------
# Trunk roads
# ---------------------------------------------------------------------------


def test_points_on_trunk_and_trunk_link_edges_are_not_placed(tmp_path: Path) -> None:
    """Four 60 m streets from node 1 (three points each). Excluding the exact values
    ``trunk`` and ``trunk_link`` leaves the street OSM calls residential and the one
    it tags with BOTH residential and trunk: the test is on the whole value, as
    legacy's ``highway NOT IN ('trunk','trunk_link')`` is on the stored text."""
    graph = _star(["residential", "trunk", "trunk_link", ["trunk", "residential"]])

    every = _walk(tmp_path, graph)
    assert len(every) == 12

    kept = _walk(tmp_path, graph, exclude_highways=("trunk", "trunk_link"))
    assert len(kept) == 6
    assert {a["edge_v"] for _, a in kept} == {"2", "5"}


def test_a_trunk_point_does_not_shadow_the_junction_point_of_another_street(
    tmp_path: Path,
) -> None:
    """Legacy never creates the trunk points, so the one at a shared junction cannot
    take the place of a residential street's. The trunk street is walked first here,
    so a dedup that ran before the exclusion would keep ITS junction point and then
    lose it, and the residential street would have none."""
    graph = _star(["trunk", "residential"])

    kept = _walk(
        tmp_path,
        graph,
        exclude_highways=("trunk", "trunk_link"),
        dedup_coincident=True,
    )
    at_junction = [a for p, a in kept if abs(p.x) < 1e-9 and abs(p.y) < 1e-9]
    assert [a["edge_v"] for a in at_junction] == ["3"]
    assert len(kept) == 3


def test_the_exclusion_does_not_renumber_the_surviving_points(tmp_path: Path) -> None:
    """The walk counter advances for every position before any filter, so a point
    keeps its index whether or not another street's points are excluded."""
    graph = _star(["trunk", "residential"])
    every = {a["point_index"] for _, a in _walk(tmp_path, graph)}
    kept = {
        a["point_index"] for _, a in _walk(tmp_path, graph, exclude_highways=("trunk",))
    }
    assert kept == {3, 4, 5}
    assert kept < every


def test_the_exclusion_follows_its_edge_past_a_street_with_no_length(
    tmp_path: Path,
) -> None:
    """A zero-length street (its ends share a place) takes no part in the walk, so
    the way kinds must be cut the same as the edges: here the trunk street is the
    second row of the table but the first one walked."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    for node, (x, y) in {1: (0, 0), 2: (0, 0), 3: (60, 0), 4: (0, 60)}.items():
        g.add_node(node, x=x, y=y)
    g.add_edge(1, 2, key=0, highway="residential")
    g.add_edge(1, 3, key=0, highway="trunk")
    g.add_edge(1, 4, key=0, highway="residential")

    kept = _walk(tmp_path, g, exclude_highways=("trunk",))
    assert {a["edge_v"] for _, a in kept} == {"4"}
    assert len(kept) == 3


def test_excluding_highways_needs_a_network_that_records_them(tmp_path: Path) -> None:
    graph = _star(["residential", "trunk"])
    with pytest.raises(ValueError, match="does not record it"):
        _walk(tmp_path, graph, highway_column=False, exclude_highways=("trunk",))
    # No rule, no need for the column.
    assert len(_walk(tmp_path, graph, highway_column=False)) == 6


# ---------------------------------------------------------------------------
# Whole-metre offsets
# ---------------------------------------------------------------------------


def _street_of(length_m: float) -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=length_m, y=0)
    g.add_edge(1, 2, key=0, highway="residential")
    return g


def test_offsets_are_rounded_half_to_even_like_postgres(tmp_path: Path) -> None:
    """A 100.5 m street has its points at 0, 30, 60, 90 m, so the distance to node 2
    is 100.5, 70.5, 40.5 and 10.5: rounded half to even they are 100, 70, 40, 10
    (half up would give 101, 71, 41, 11). The distance to node 1 is already whole,
    and no coordinate moves."""
    graph = _street_of(100.5)

    plain = _walk(tmp_path, graph)
    assert [a["n2_distance"] for _, a in plain] == [100.5, 70.5, 40.5, 10.5]

    whole = _walk(tmp_path, graph, integer_offsets=True)
    assert [a["n1_distance"] for _, a in whole] == [0.0, 30.0, 60.0, 90.0]
    assert [a["n2_distance"] for _, a in whole] == [100.0, 70.0, 40.0, 10.0]
    assert [p.x for p, _ in whole] == [p.x for p, _ in plain]  # no coordinate moves
    assert [p.x for p, _ in whole] == pytest.approx([0, 30, 60, 90])


def test_offsets_round_each_end_on_its_own(tmp_path: Path) -> None:
    """101.4 m: node 2 is 101.4 - 30 k away, node 1 is exact; both round to the
    nearest metre."""
    whole = _walk(tmp_path, _street_of(101.4), integer_offsets=True)
    assert [a["n2_distance"] for _, a in whole] == [101.0, 71.0, 41.0, 11.0]
