"""DuckDB PBF-network adapter contracts."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import osmium
import pandas as pd
import pytest
from shapely.geometry import box

from ghsci.storage.duckdb.osm_network import (
    _MEMORY_CEILING_MIB,
    _MEMORY_FLOOR_MIB,
    DuckDbOsmPbfNetworkReader,
    OsmPbfNetworkReadError,
    _configure_session,
    _host_memory_limit_mib,
    _profile_predicate,
)
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmTagExclusion,
)


def _write_pbf(
    path: Path,
    *,
    nodes: list[tuple[int, float, float]],
    ways: list[tuple[int, list[int], dict[str, str]]],
) -> None:
    with osmium.SimpleWriter(str(path), overwrite=True) as writer:
        for node_id, lon, lat in nodes:
            writer.add_node(osmium.osm.mutable.Node(id=node_id, location=(lon, lat)))
        for way_id, refs, tags in ways:
            writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))


def _spec(*, bidirectional: bool = True) -> OsmNetworkReadSpec:
    return OsmNetworkReadSpec(
        required_tags=("highway",),
        exclusions=(OsmTagExclusion(key="access", pattern="private"),),
        bidirectional=bidirectional,
    )


@pytest.mark.unit
def test_profile_predicate_rejects_unsafe_tag_keys() -> None:
    spec = OsmNetworkReadSpec(
        required_tags=("highway']; DROP TABLE raw_osm; --",),
        exclusions=(),
        bidirectional=True,
    )
    with pytest.raises(OsmPbfNetworkReadError) as exc:
        _profile_predicate(spec)
    assert exc.value.error_code == "osm_network_profile_invalid"


@pytest.mark.unit
def test_profile_predicate_rejects_invalid_regex() -> None:
    spec = OsmNetworkReadSpec(
        required_tags=("highway",),
        exclusions=(OsmTagExclusion(key="access", pattern="["),),
        bidirectional=True,
    )
    with pytest.raises(OsmPbfNetworkReadError) as exc:
        _profile_predicate(spec)
    assert exc.value.error_code == "osm_network_profile_invalid"


@pytest.mark.unit
def test_direction_builder_matches_osmnx_oneway_rules() -> None:
    frame = pd.DataFrame(
        {
            "u": [1, 2, 3, 4],
            "v": [2, 3, 4, 5],
            "ux": [0.0, 1.0, 2.0, 3.0],
            "uy": [0.0, 0.0, 0.0, 0.0],
            "vx": [1.0, 2.0, 3.0, 4.0],
            "vy": [0.0, 0.0, 0.0, 0.0],
            "oneway": [None, "yes", "-1", None],
            "junction": [None, None, None, "roundabout"],
        }
    )
    reader = DuckDbOsmPbfNetworkReader()

    walking = reader._directed_edges(frame, bidirectional=True)  # noqa: SLF001
    assert list(zip(walking.u, walking.v, strict=True)) == [
        (1, 2),
        (2, 3),
        (3, 4),
        (4, 5),
        (2, 1),
        (3, 2),
        (4, 3),
        (5, 4),
    ]

    driving = reader._directed_edges(frame, bidirectional=False)  # noqa: SLF001
    assert list(zip(driving.u, driving.v, strict=True)) == [
        (1, 2),
        (2, 3),
        (4, 3),
        (4, 5),
        (2, 1),
    ]


@pytest.mark.unit
def test_reader_filters_private_way_and_normalizes_coordinates(tmp_path: Path) -> None:
    pbf = tmp_path / "network.osm.pbf"
    _write_pbf(
        pbf,
        nodes=[
            (1, 0.12345678, 0.1),
            (2, 0.2, 0.1),
            (3, 0.3, 0.1),
        ],
        ways=[
            (10, [1, 1, 2], {"highway": "residential", "oneway": "yes"}),
            (11, [2, 3], {"highway": "service", "access": "private"}),
        ],
    )
    result = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
        pbf_path=pbf,
        guarded_polygon=box(0.0, 0.0, 0.25, 0.2),
        spec=_spec(),
    )

    assert result.stats.selected_ways == 1
    assert result.stats.selected_nodes == 2
    assert result.stats.forward_segments == 1
    assert result.stats.directed_segments == 2
    assert result.nodes.set_index("id").street_count.to_dict() == {1: 1, 2: 1}
    assert result.nodes.loc[result.nodes.id == 1].geometry.iloc[0].x == 0.1234568
    assert set(zip(result.edges.u, result.edges.v, strict=True)) == {(1, 2), (2, 1)}
    assert not list((tmp_path / "spill").iterdir())

    driving = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
        pbf_path=pbf,
        guarded_polygon=box(0.0, 0.0, 0.25, 0.2),
        spec=_spec(bidirectional=False),
    )
    assert list(zip(driving.edges.u, driving.edges.v, strict=True)) == [(1, 2)]
    assert driving.nodes.set_index("id").street_count.to_dict() == {1: 1, 2: 1}


@pytest.mark.unit
def test_reader_fails_closed_on_missing_way_reference(tmp_path: Path) -> None:
    pbf = tmp_path / "incomplete.osm.pbf"
    _write_pbf(
        pbf,
        nodes=[(1, 0.1, 0.1)],
        ways=[(10, [1, 999], {"highway": "residential"})],
    )
    with pytest.raises(OsmPbfNetworkReadError) as exc:
        DuckDbOsmPbfNetworkReader(temp_parent=tmp_path).read(
            pbf_path=pbf,
            guarded_polygon=box(0.0, 0.0, 0.2, 0.2),
            spec=_spec(),
        )
    assert exc.value.error_code == "osm_incomplete_way_references"


@pytest.mark.unit
def test_reader_counts_ring_and_parallel_physical_streets(tmp_path: Path) -> None:
    pbf = tmp_path / "ring-and-parallels.osm.pbf"
    _write_pbf(
        pbf,
        nodes=[(1, 0.1, 0.1), (2, 0.2, 0.1), (3, 0.15, 0.2)],
        ways=[
            (10, [1, 2, 3, 1], {"highway": "residential"}),
            (11, [1, 2], {"highway": "residential"}),
        ],
    )
    result = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
        pbf_path=pbf,
        guarded_polygon=box(0.0, 0.0, 0.3, 0.3),
        spec=_spec(),
    )

    assert result.stats.forward_segments == 4
    assert result.stats.directed_segments == 8
    # Ring closure contributes at both endpoint incidences, while a parallel
    # physical way remains a distinct street.
    assert result.nodes.set_index("id").street_count.to_dict() == {1: 3, 2: 3, 3: 2}
    assert sum((result.edges.u == 1) & (result.edges.v == 2)) == 2
    assert sum((result.edges.u == 2) & (result.edges.v == 1)) == 2


@pytest.mark.unit
def test_reader_returns_typed_error_for_empty_extract(tmp_path: Path) -> None:
    pbf = tmp_path / "empty.osm.pbf"
    _write_pbf(pbf, nodes=[(1, 0.1, 0.1)], ways=[])

    with pytest.raises(OsmPbfNetworkReadError) as exc:
        DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
            pbf_path=pbf,
            guarded_polygon=box(0.0, 0.0, 0.2, 0.2),
            spec=_spec(),
        )
    assert exc.value.error_code == "osm_network_graph_empty"


@pytest.mark.unit
def test_reader_returns_typed_error_for_corrupt_pbf(tmp_path: Path) -> None:
    pbf = tmp_path / "corrupt.osm.pbf"
    pbf.write_bytes(b"not a pbf")

    with pytest.raises(OsmPbfNetworkReadError) as exc:
        DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
            pbf_path=pbf,
            guarded_polygon=box(0.0, 0.0, 0.2, 0.2),
            spec=_spec(),
        )
    assert exc.value.error_code == "osm_pbf_invalid"


@pytest.mark.unit
def test_reader_classifies_missing_spatial_runtime_as_compatibility_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pbf = tmp_path / "network.osm.pbf"
    pbf.touch()

    class _Connection:
        def execute(self, *_args, **_kwargs):
            raise __import__("duckdb").CatalogException("spatial is unavailable")

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "ghsci.storage.duckdb.osm_network.duckdb.connect", lambda: _Connection()
    )
    with pytest.raises(OsmPbfNetworkReadError) as exc:
        DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
            pbf_path=pbf,
            guarded_polygon=box(0.0, 0.0, 0.2, 0.2),
            spec=_spec(),
        )
    assert exc.value.error_code == "columnar_backend_unavailable"


@pytest.mark.unit
def test_reader_is_independent_of_pbf_element_order(tmp_path: Path) -> None:
    pbf = tmp_path / "ways-before-nodes.osm.pbf"
    with osmium.SimpleWriter(str(pbf), overwrite=True) as writer:
        writer.add_way(
            osmium.osm.mutable.Way(id=10, nodes=[1, 2], tags={"highway": "residential"})
        )
        writer.add_node(osmium.osm.mutable.Node(id=2, location=(0.2, 0.1)))
        writer.add_node(osmium.osm.mutable.Node(id=1, location=(0.1, 0.1)))

    result = DuckDbOsmPbfNetworkReader(
        temp_parent=tmp_path / "spill", minimum_temp_free_bytes=0
    ).read(
        pbf_path=pbf,
        guarded_polygon=box(0.0, 0.0, 0.3, 0.2),
        spec=_spec(),
    )
    assert result.nodes.id.tolist() == [1, 2]
    assert set(zip(result.edges.u, result.edges.v, strict=True)) == {(1, 2), (2, 1)}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cores", "expected"),
    [
        (1, _MEMORY_FLOOR_MIB),
        (4, _MEMORY_FLOOR_MIB),
        (16, 2048),
        (64, _MEMORY_CEILING_MIB),
    ],
)
def test_memory_limit_scales_with_the_host(
    cores: int, expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fixed cap fails on exactly the boxes that build the large cities.

    DuckDB partitions hash joins and window operators per thread, so the part
    of the working set that cannot spill grows with the core count. The same
    metro-scale AOI that completed on 16 threads under the old fixed 768 MiB
    ran out of memory on 32 and again on 64.
    """

    monkeypatch.setattr("ghsci.storage.duckdb.osm_network.os.cpu_count", lambda: cores)
    assert _host_memory_limit_mib() == expected


@pytest.mark.unit
def test_session_trades_scan_order_for_spillable_intermediates() -> None:
    """Every result carries an explicit total ORDER BY, so order is free here.

    Keeping insertion order is what pins the large intermediates in memory.
    Dropping it is the difference between a metro AOI completing and failing,
    and the thread bound keeps each thread's share of the budget allocatable.

    That DuckDB accepts these statements is covered by every other test in this
    module, which reads through the real configured session.
    """

    issued: list[tuple[str, list[object]]] = []

    class _Recorder:
        def execute(self, sql: str, parameters: list[object] | None = None) -> None:
            issued.append((sql, parameters or []))

    _configure_session(
        cast("Any", _Recorder()), memory_limit_mib=1024, spill_dir="/spill"
    )

    assert ("SET preserve_insertion_order = false", []) in issued
    # 1024 MiB / 64 MiB per thread.
    assert ("SET threads = ?", [16]) in issued
    assert ("SET memory_limit = ?", ["1024 MiB"]) in issued
    assert ("SET temp_directory = ?", ["/spill"]) in issued


@pytest.mark.unit
def test_reader_fails_admission_when_spill_capacity_is_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pbf = tmp_path / "network.osm.pbf"
    pbf.touch()
    monkeypatch.setattr(
        "ghsci.storage.duckdb.osm_network.shutil.disk_usage",
        lambda _path: SimpleNamespace(free=0),
    )

    with pytest.raises(OsmPbfNetworkReadError) as exc:
        DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read(
            pbf_path=pbf,
            guarded_polygon=box(0.0, 0.0, 0.2, 0.2),
            spec=_spec(),
        )
    assert exc.value.error_code == "columnar_temp_storage_exhausted"
