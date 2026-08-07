"""Tier 2 — the AOI pre-clip's reference-completeness invariant.

QuackOSM ANTI-JOINs away any element whose refs are not all resolvable: one
missing node silently deletes the entire way, with no warning and no error. So
the property that matters is not "the clip is smaller" but "nothing in the clip
dangles" — and that is checkable without QuackOSM at all, which is what makes it
fast and deterministic.

The hazard is not hypothetical. A relation depth of 0 — what a plain
complete-ways extract does — leaves 367 relations reference-broken on the real
Slovenia extract, 134 of them multipolygon/boundary. Those are exactly the
polygons ``OpenSpaceLoader`` measures its 1.5 ha park gate against.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import osmium
import pytest

from ghsci.loaders.builtins import _osm_clip
from ghsci.loaders.builtins._osm_clip import clip_pbf_to_bbox
from tests.fixtures.osm_fixtures import (
    HAZARD_BBOX,
    write_consumer_scope_pbf,
    write_relation_hazard_pbf,
    write_tiny_pbf,
)

pytestmark = pytest.mark.unit

DISJOINT_BBOX = (-180.0, -89.0, -179.0, -88.0)  # Antarctica


@pytest.fixture(autouse=True)
def _clip_every_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real threshold is 32 MB — no fixture reaches it, and the threshold
    itself is tested separately."""
    monkeypatch.setattr(_osm_clip, "MIN_CLIP_BYTES", 0)
    # Existing unit tests pin the portable fallback. Native behavior has a
    # dedicated contract test below and must not depend on a developer's PATH.
    monkeypatch.setattr(_osm_clip, "_native_osmium_executable", lambda: None)


def _contents(
    path: Path,
) -> tuple[set[int], dict[int, list[int]], dict[int, list[int]]]:
    """``(node ids, way id -> node refs, relation id -> member way ids)``."""
    nodes: set[int] = set()
    ways: dict[int, list[int]] = {}
    relations: dict[int, list[int]] = {}
    for obj in osmium.FileProcessor(str(path)):
        if isinstance(obj, osmium.osm.Node):
            nodes.add(obj.id)
        elif isinstance(obj, osmium.osm.Way):
            ways[obj.id] = [n.ref for n in obj.nodes]
        elif isinstance(obj, osmium.osm.Relation):
            relations[obj.id] = [m.ref for m in obj.members if m.type == "w"]
    return nodes, ways, relations


def test_no_way_in_the_clip_has_a_dangling_node_ref(tmp_path: Path) -> None:
    """THE invariant. A way missing one node is deleted wholesale downstream."""
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_relation_hazard_pbf(src)
    assert clip_pbf_to_bbox(src, HAZARD_BBOX, dest)

    nodes, ways, _ = _contents(dest)
    dangling = {wid: [r for r in refs if r not in nodes] for wid, refs in ways.items()}
    assert not any(dangling.values()), f"ways with unresolvable node refs: {dangling}"


def test_no_relation_in_the_clip_has_a_dangling_member_way(tmp_path: Path) -> None:
    """The half a complete-ways extract gets wrong: it completes ways, not
    relation members, so a multipolygon keeps a ref to a ring segment that was
    dropped."""
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_relation_hazard_pbf(src)
    assert clip_pbf_to_bbox(src, HAZARD_BBOX, dest)

    _, ways, relations = _contents(dest)
    dangling = {
        rid: [m for m in members if m not in ways] for rid, members in relations.items()
    }
    assert not any(dangling.values()), f"relations with missing member ways: {dangling}"


def test_a_multipolygon_reaching_outside_the_bbox_survives_whole(
    tmp_path: Path,
) -> None:
    """Only one of the park's three ring ways touches the bbox. All three, and
    every node they reference, must come through — the area gate downstream is
    computed on the whole polygon, so a partial ring is worse than none."""
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_relation_hazard_pbf(src)
    assert clip_pbf_to_bbox(src, HAZARD_BBOX, dest)

    nodes, ways, relations = _contents(dest)
    assert 301 in relations
    assert {201, 202, 203} <= set(ways)
    assert {101, 102, 103, 104} <= nodes


def test_a_way_straddling_the_boundary_keeps_its_outside_node(
    tmp_path: Path,
) -> None:
    """Node 402 is outside the bbox. Dropping it would delete way 501 entirely;
    truncating the geometry would shorten it. Neither is acceptable."""
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_relation_hazard_pbf(src)
    assert clip_pbf_to_bbox(src, HAZARD_BBOX, dest)

    nodes, ways, _ = _contents(dest)
    assert ways.get(501) == [401, 402]
    assert {401, 402} <= nodes


def test_a_disjoint_bbox_writes_nothing_and_says_so(tmp_path: Path) -> None:
    """No node inside means no element intersects, so the parse yields zero rows
    either way. Returning None keeps an empty PBF away from ST_READOSM and
    leaves the caller on the original file."""
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_relation_hazard_pbf(src)

    assert clip_pbf_to_bbox(src, DISJOINT_BBOX, dest) is None
    assert not dest.exists()


def test_an_unsorted_input_is_refused_rather_than_under_selected(
    tmp_path: Path,
) -> None:
    """Reference completion requires a sorted file. Geofabrik is sorted; an
    operator upload may not be, and the failure mode is a silently smaller
    result — so it is refused, and the caller uses the original."""
    src, dest = tmp_path / "unsorted.osm.pbf", tmp_path / "clip.osm.pbf"
    from osmium import SimpleWriter
    from osmium.osm.mutable import Node

    with SimpleWriter(str(src)) as writer:
        writer.add_node(Node(id=50, location=(7.4210, 43.7310)))
        writer.add_node(Node(id=10, location=(7.4211, 43.7311)))

    assert clip_pbf_to_bbox(src, HAZARD_BBOX, dest) is None
    assert not dest.exists()


def test_a_small_extract_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Below the threshold the trade inverts: the clip's memory cost is flat
    (~1.4 GB even for Monaco) while the time saved scales with extract size."""
    monkeypatch.setattr(_osm_clip, "MIN_CLIP_BYTES", 32 * 1024 * 1024)
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_tiny_pbf(src)

    assert clip_pbf_to_bbox(src, HAZARD_BBOX, dest) is None
    assert not dest.exists()


def test_native_consumer_scope_completes_geometry_but_not_remote_route(
    tmp_path: Path,
) -> None:
    """Native smart extraction expands exactly the relation types QuackOSM
    materializes, not an unrelated route that happens to touch an AOI way."""
    executable = shutil.which("osmium")
    if executable is None:
        pytest.skip("osmium-tool is not installed")

    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_consumer_scope_pbf(src)
    stats = _osm_clip._extract_consumer_scoped_with_osmium(
        src, HAZARD_BBOX, dest, executable=executable
    )
    nodes, ways, relations = _contents(dest)

    assert stats.input_bytes == src.stat().st_size
    assert {20, 21, 50} <= set(relations)
    assert {10, 11, 12, 32} <= set(ways)
    assert {1, 2, 3, 4, 30, 31} <= nodes
    assert 42 not in ways
    assert {40, 41}.isdisjoint(nodes)


def test_native_dispatch_is_memory_admitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_tiny_pbf(src)
    monkeypatch.setattr(_osm_clip, "_native_osmium_executable", lambda: "/x/osmium")
    monkeypatch.setattr(
        _osm_clip,
        "_available_memory_bytes",
        lambda: _osm_clip.NATIVE_OSMIUM_MIN_AVAILABLE_BYTES,
    )
    calls: list[str] = []

    def _native(*_args: object, **_kwargs: object) -> _osm_clip.CompleteExtractStats:
        calls.append("native")
        return _osm_clip.CompleteExtractStats(
            seeded_nodes=None,
            input_bytes=src.stat().st_size,
            output_bytes=123,
        )

    monkeypatch.setattr(_osm_clip, "_extract_consumer_scoped_with_osmium", _native)
    result = clip_pbf_to_bbox(src, HAZARD_BBOX, dest)

    assert result is not None
    assert result.completeness_strategy == (
        "consumer_scoped_complete_ways_geometry_relations"
    )
    assert calls == ["native"]


def test_low_memory_uses_legacy_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dest = tmp_path / "src.osm.pbf", tmp_path / "clip.osm.pbf"
    write_tiny_pbf(src)
    monkeypatch.setattr(_osm_clip, "_native_osmium_executable", lambda: "/x/osmium")
    monkeypatch.setattr(_osm_clip, "_available_memory_bytes", lambda: 0)
    calls: list[str] = []

    def _legacy(*_args: object, **_kwargs: object) -> _osm_clip.CompleteExtractStats:
        calls.append("legacy")
        return _osm_clip.CompleteExtractStats(
            seeded_nodes=2,
            input_bytes=src.stat().st_size,
            output_bytes=123,
        )

    monkeypatch.setattr(_osm_clip, "extract_complete_pbf_to_bbox", _legacy)
    result = clip_pbf_to_bbox(src, HAZARD_BBOX, dest)

    assert result is not None
    assert result.completeness_strategy == (
        "legacy_complete_references_depth_2_fallback"
    )
    assert calls == ["legacy"]
