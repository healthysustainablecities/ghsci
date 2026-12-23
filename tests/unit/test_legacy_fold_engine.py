"""Tier 2 — the network loader writes the artifact OSMnx's build of the fold gives.

``test_columnar_fold_build.py`` holds the engine against OSMnx on many networks; this
holds the loader around it: the files, their hashes and the counters it records.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghsci._hashing import sha256_file
from ghsci.loaders.builtins import network as net
from ghsci.loaders.builtins._legacy_network import legacy_network_sha256
from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams
from ghsci.loaders.builtins.osm_assets import PreparedOsmAsset
from ghsci.loaders.builtins.osm_network_extract import PbfMetadata
from ghsci.spatial.network_versions import COLUMNAR_FOLD_VERSION
from ghsci.storage.errors import ExpectationSuiteFailed
from tests._support.fold_oracle import Way, osmnx_build, write_pbf
from tests.unit.test_network_loader import (
    _make_ctx,
    _make_osm_upstream,
    _make_region_upstream,
)

pytestmark = pytest.mark.unit

_CRS = "EPSG:32633"
_COLUMNS, _ROWS = 6, 5


def _node(column: int, row: int) -> int:
    return 1 + column + _COLUMNS * row


def _lattice() -> tuple[list[tuple[int, float, float]], list[Way]]:
    """Streets on a lattice inside the synthetic region: rows run the whole width
    (their inner nodes are chain nodes to simplify away), columns cross at three
    places, one row is one-way, and a stub too short to keep hangs off a corner."""
    nodes = [
        (
            _node(c, r),
            round(12.492 + 0.002 * c, 7),
            round(44.992 + 0.002 * r, 7),
        )
        for r in range(_ROWS)
        for c in range(_COLUMNS)
    ]
    stub = _node(_COLUMNS - 1, _ROWS - 1) + 1
    nodes.append((stub, nodes[_node(0, 0) - 1][1], round(44.992 - 0.0001, 7)))
    ways: list[Way] = []
    for r in range(_ROWS):
        tags = {"highway": "residential"}
        if r == 1:
            tags["oneway"] = "yes"
        ways.append((100 + r, [_node(c, r) for c in range(_COLUMNS)], tags))
    for c in (0, 2, _COLUMNS - 1):
        ways.append(
            (200 + c, [_node(c, r) for r in range(_ROWS)], {"highway": "footway"})
        )
    ways.append((300, [_node(0, 0), stub], {"highway": "service"}))
    return nodes, sorted(ways)


def _derive(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    pbf: Path,
    bounds: tuple[float, float, float, float] = (-180.0, -90.0, 180.0, 90.0),
) -> dict[str, Any]:
    """The sentinel attributes of one ``NetworkLoader.derive`` over ``pbf``."""
    sha = sha256_file(pbf)
    prepared = PreparedOsmAsset(
        path=pbf,
        content_sha256=sha,
        raw_content_sha256=sha,
        requested_bounds=None,
        source_bounds=None,
        source_replication_timestamp=None,
        extractor_version="test",
        completeness_strategy="source_passthrough",
        input_bytes=pbf.stat().st_size,
        output_bytes=pbf.stat().st_size,
        seeded_nodes=None,
    )
    monkeypatch.setattr(
        net,
        "_network_pbf_from_upstream",
        lambda *_, **__: prepared,
    )
    # The file's header has no box; its coverage is not what is tested here.
    monkeypatch.setattr(
        net,
        "read_pbf_metadata",
        lambda _: PbfMetadata(bounds, None),
    )
    region, _ = _make_region_upstream()
    osm = _make_osm_upstream(root / "raw" / "fake.pbf")
    params = NetworkLoaderParams(
        feature_type_id="00000000-0000-0000-0000-0000000000a1",
        target_crs=_CRS,
        legacy_fold={"dangle_prune_m": 15.0},
    )
    ctx = _make_ctx(work_dir=root, params_dict=params.model_dump())
    batch = NetworkLoader().derive(ctx, {"region": region, "osm": osm})
    [sentinel] = batch.features
    return dict(sentinel.attributes_json)


def test_the_loader_writes_the_artifact_osmnx_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pbf = tmp_path / "net.osm.pbf"
    write_pbf(pbf, *_lattice())
    attrs = _derive(monkeypatch, tmp_path / "loader", pbf)
    _, polygon = _make_region_upstream()
    (tmp_path / "osmnx").mkdir()
    nodes, edges, report = osmnx_build(
        pbf, polygon, tmp_path / "osmnx", target_crs=_CRS
    )

    assert attrs["network_builder_version"] == COLUMNAR_FOLD_VERSION
    assert attrs["semantic_legacy_network_sha256"] == legacy_network_sha256(
        nodes, edges
    )
    for name in ("nodes", "edges"):
        written = Path(attrs[f"{name}_path"]).read_bytes()
        assert written == (tmp_path / "osmnx" / f"{name}.parquet").read_bytes(), name
    assert attrs["legacy_fold"] == {
        "version": "legacy-fold-v1",
        "dangle_prune_m": 15.0,
        **report,
        "single_overpass_request": True,
    }
    # The network is not trivial: chains simplified, the stub pruned, one-way street.
    assert report["edges_pruned"] >= 1
    assert report["arcs_read"] > report["streets_folded"] > 5


def test_an_uploaded_file_that_does_not_cover_the_area_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pbf = tmp_path / "net.osm.pbf"
    write_pbf(pbf, *_lattice())
    with pytest.raises(ExpectationSuiteFailed) as caught:
        _derive(
            monkeypatch, tmp_path / "loader", pbf, bounds=(12.49, 44.99, 12.5, 45.0)
        )
    assert caught.value.context["error_code"] == "osm_source_coverage_insufficient"
