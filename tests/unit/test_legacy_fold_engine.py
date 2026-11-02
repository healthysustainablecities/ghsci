"""Tier 2 — the network loader builds the legacy fold on arrays, and can go back.

``columnar_v1`` with a ``legacy_fold`` runs ``spatial/columnar_fold_build.py`` where
``legacy_osmnx_xml`` runs OSMnx and networkx. The two must write the same artifact:
the loader is run both ways on one PBF and compared on both identities (the tables'
hash and the parquet bytes), the counters of what the fold did and the files
themselves. A network the arrays cannot promise OSMnx's exact result for is built by
OSMnx, and any other failure stays a failure. ``test_columnar_fold_build.py`` holds
the engine against OSMnx on many networks; this holds the loader around it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from ghsci._hashing import sha256_file
from ghsci.loaders.builtins import network as net
from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams
from ghsci.loaders.builtins.osm_assets import PreparedOsmAsset
from ghsci.loaders.builtins.osm_network_extract import (
    NetworkExtractionError,
    PbfMetadata,
)
from ghsci.spatial import columnar_fold
from ghsci.spatial.network_versions import COLUMNAR_FOLD_VERSION
from ghsci.storage.errors import ExpectationSuiteFailed
from tests._support.fold_oracle import Way, write_pbf
from tests.unit.test_network_loader import (
    _make_ctx,
    _make_osm_upstream,
    _make_region_upstream,
)

pytestmark = pytest.mark.unit

_CRS = "EPSG:32633"
_COLUMNS, _ROWS = 6, 5
_COUNTERS = {
    "arcs_read",
    "merged_distinct_ways",
    "streets_folded",
    "edges_pruned",
    "nodes_pruned",
}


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


def _three_islands() -> tuple[list[tuple[int, float, float]], list[Way]]:
    """Three separate streets of equal size: the largest component holds a third of
    the nodes, which is the case networkx orders by a set and the arrays hand back."""
    nodes = [
        (
            1 + i + 3 * island,
            round(12.492 + 0.003 * i, 7),
            round(44.992 + 0.003 * island, 7),
        )
        for island in range(3)
        for i in range(3)
    ]
    ways: list[Way] = [
        (
            10 + island,
            [1 + i + 3 * island for i in range(3)],
            {"highway": "residential"},
        )
        for island in range(3)
    ]
    return nodes, ways


def _derive(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    pbf: Path,
    **settings: Any,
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
        lambda *_, **__: (
            prepared,
            PbfMetadata(
                bounds=(-180.0, -90.0, 180.0, 90.0), replication_timestamp=None
            ),
        ),
    )
    region, _ = _make_region_upstream()
    osm = _make_osm_upstream(root / "raw" / "fake.pbf")
    params = NetworkLoaderParams(
        feature_type_id="00000000-0000-0000-0000-0000000000a1",
        target_crs=_CRS,
        legacy_fold={"dangle_prune_m": 15.0},
        **settings,
    )
    ctx = _make_ctx(work_dir=root, params_dict=params.model_dump())
    batch = NetworkLoader().derive(ctx, {"region": region, "osm": osm})
    [sentinel] = batch.features
    return dict(sentinel.attributes_json)


def _pbf(root: Path, built: tuple[list[Any], list[Way]]) -> Path:
    pbf = root / "net.osm.pbf"
    root.mkdir(parents=True, exist_ok=True)
    write_pbf(pbf, *built)
    return pbf


_OSMNX: dict[str, Any] = {"builder_backend": "legacy_osmnx_xml"}
_ARRAYS: dict[str, Any] = {
    "builder_backend": "columnar_v1",
    "fallback_to_legacy_on_compatibility_error": True,
}


def test_the_arrays_write_the_artifact_osmnx_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pbf = _pbf(tmp_path, _lattice())
    oracle = _derive(monkeypatch, tmp_path / "oracle", pbf, **_OSMNX)
    engine = _derive(monkeypatch, tmp_path / "engine", pbf, **_ARRAYS)

    assert oracle["network_builder_backend_used"] == "legacy_osmnx_xml"
    assert engine["network_builder_backend_used"] == "columnar_v1"
    assert engine["network_builder_fallback_used"] is False
    assert engine["network_builder_version"] == COLUMNAR_FOLD_VERSION
    # Both identities, and the counters the manifest keeps of what the fold did.
    for key in (
        "semantic_legacy_network_sha256",
        "artifact_sha256",
        "n_nodes",
        "n_edges",
    ):
        assert engine[key] == oracle[key], key
    assert engine["legacy_fold"] == oracle["legacy_fold"]
    # The files themselves.
    for key in ("nodes_path", "edges_path"):
        assert Path(engine[key]).read_bytes() == Path(oracle[key]).read_bytes(), key
    # A different builder is a different cache entry, so neither can stand in for the
    # other in a project's cache.
    assert engine["network_cache_key"] != oracle["network_cache_key"]
    # The network is not trivial: chains simplified, the stub pruned, one-way street.
    report = engine["legacy_fold"]
    assert _COUNTERS <= set(report)
    assert report["edges_pruned"] >= 1
    assert report["arcs_read"] > report["streets_folded"] > 5


def test_a_network_the_arrays_cannot_promise_is_built_by_osmnx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pbf = _pbf(tmp_path, _three_islands())
    oracle = _derive(monkeypatch, tmp_path / "oracle", pbf, **_OSMNX)
    handed_back = _derive(monkeypatch, tmp_path / "engine", pbf, **_ARRAYS)

    assert handed_back["network_builder_backend_requested"] == "columnar_v1"
    assert handed_back["network_builder_backend_used"] == "legacy_osmnx_xml"
    assert handed_back["network_builder_fallback_used"] is True
    assert (
        handed_back["network_builder_fallback_error_code"] == "columnar_fold_set_order"
    )
    for key in ("semantic_legacy_network_sha256", "artifact_sha256", "legacy_fold"):
        assert handed_back[key] == oracle[key], key


def test_without_the_fallback_a_hand_back_is_a_failure_and_osmnx_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        NetworkLoader,
        "_build_graph",
        lambda self, **kwargs: pytest.fail("OSMnx must not run"),
    )
    pbf = _pbf(tmp_path, _three_islands())
    with pytest.raises(ExpectationSuiteFailed) as caught:
        _derive(
            monkeypatch,
            tmp_path / "engine",
            pbf,
            builder_backend="columnar_v1",
            fallback_to_legacy_on_compatibility_error=False,
        )
    assert caught.value.context["error_code"] == "columnar_fold_set_order"


@pytest.mark.parametrize("error_code", ["osm_pbf_unsorted", "osm_network_graph_empty"])
def test_a_failure_that_is_not_a_hand_back_is_not_hidden_by_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    def refuse(self: NetworkLoader, **kwargs: Any) -> Any:
        raise NetworkExtractionError("refused", error_code=error_code)

    monkeypatch.setattr(NetworkLoader, "_build_columnar_fold", refuse)
    monkeypatch.setattr(
        NetworkLoader,
        "_build_graph",
        lambda self, **kwargs: pytest.fail("OSMnx must not run"),
    )
    pbf = _pbf(tmp_path, _lattice())
    with pytest.raises(ExpectationSuiteFailed) as caught:
        _derive(monkeypatch, tmp_path / "engine", pbf, **_ARRAYS)
    assert caught.value.context["error_code"] == error_code


def test_every_hand_back_the_engine_can_make_is_a_compatibility_failure() -> None:
    """A code the engine raises as ``FoldUnsupported`` that the loader did not list
    would fail the run where OSMnx could have built the network."""
    source = Path(columnar_fold.__file__).read_text()
    codes = set(re.findall(r'error_code="(columnar_fold_\w+)"', source))
    assert codes == {"columnar_fold_set_order", "columnar_fold_impossible_pattern"}
    assert codes <= net._COLUMNAR_COMPATIBILITY_FAILURES  # noqa: SLF001
