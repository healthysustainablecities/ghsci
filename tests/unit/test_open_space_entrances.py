"""Entrance-first open-space access: a park is entered where
routable edges cross its boundary; only a polygon no edge crosses falls back
to the sampled boundary, and the fallback is flagged. legacy_v0 keeps the
20 m sampled boundary bit-for-bit."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
import shapely
import shapely.geometry as sg

from ghsci.indicators.builtins._accessibility_core import _EdgeIndex
from ghsci.indicators.builtins.accessibility import (
    _boundary_crossings,
    _entry_model_all_fallback,
    _entry_model_lineage,
    _filter_destinations,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

V0 = resolve_methodology("legacy_v0")
V1 = replace(resolve_methodology("legacy_v0"), entrance_first=True)
"""No SHIPPED methodology enables entrance-first — every version keeps the published
open-space model (see docs/architecture/METHODOLOGY_DECISIONS.md). The
behaviour is implemented and stays covered here against an explicitly
constructed policy, so it is ready if the entrance question is revisited with
real entrance data, and so turning it on cannot land untested."""


def _spec(type_slug: str = "open_space") -> SimpleNamespace:
    return SimpleNamespace(type_slug=type_slug, predicate_kind="all", criterion="")


def _polygon_feat(poly: sg.Polygon) -> SimpleNamespace:
    return SimpleNamespace(
        type_slug="open_space",
        geometry_wkb_hex=shapely.wkb.dumps(poly).hex(),
        attributes_json={},
    )


def _index(lines: list[sg.LineString]) -> _EdgeIndex:
    return _EdgeIndex(
        tree=shapely.STRtree(lines),
        geoms=list(lines),
        endpoints=[(2 * i, 2 * i + 1) for i in range(len(lines))],
        lengths=[float(line.length) for line in lines],
    )


SQUARE = sg.box(0.0, 0.0, 400.0, 400.0)  # 1600 m perimeter → 81 sampled points


def test_crossing_edges_define_the_entrances_under_v1() -> None:
    # A north-south path crossing the park at x=100 (enters at y=0, exits at
    # y=400) and an east-west street ending INSIDE the park at (400,200)
    # → three boundary crossings: (100,0), (100,400), (400,200).
    path = sg.LineString([(100, -50), (100, 450)])
    dead_end = sg.LineString([(600, 200), (300, 200)])
    index = _index([path, dead_end])
    stats: dict[str, int] = {}

    pts = list(
        _filter_destinations(
            [_polygon_feat(SQUARE)],
            _spec(),
            "EPSG:3857",
            "EPSG:3857",
            edge_index=index,
            policy=V1,
            stats=stats,
        )
    )
    got = sorted((round(p.x), round(p.y)) for p in pts)
    assert got == [(100, 0), (100, 400), (400, 200)]
    assert stats == {"entry_polygons": 1, "entry_crossing_polygons": 1}
    assert _entry_model_lineage(stats) == {
        "entry_model": {"crossing": 1, "sampled_boundary": 0}
    }
    assert _entry_model_all_fallback(stats) is False


def test_v0_keeps_the_sampled_boundary_regardless_of_crossings() -> None:
    path = sg.LineString([(100, -50), (100, 450)])
    ring = sg.LineString(list(SQUARE.exterior.coords))  # street tracing the ring
    index = _index([path, ring])
    for policy in (None, V0):
        pts = list(
            _filter_destinations(
                [_polygon_feat(SQUARE)],
                _spec(),
                "EPSG:3857",
                "EPSG:3857",
                edge_index=index,
                policy=policy,
            )
        )
        assert len(pts) == 81  # every 20 m along the ring, as published


def test_an_uncrossed_polygon_falls_back_flagged() -> None:
    # A street runs 10 m outside the south side and never touches the park.
    street = sg.LineString([(-100, -10), (500, -10)])
    index = _index([street])
    stats: dict[str, int] = {}

    pts = list(
        _filter_destinations(
            [_polygon_feat(SQUARE)],
            _spec(),
            "EPSG:3857",
            "EPSG:3857",
            edge_index=index,
            policy=V1,
            stats=stats,
        )
    )
    assert pts and all(p.y <= 30.0 for p in pts)  # the 30 m-gated sampled boundary
    assert stats == {"entry_polygons": 1, "entry_fallback_polygons": 1}
    assert _entry_model_all_fallback(stats) is True
    assert _entry_model_lineage(stats)["entry_model"] == {
        "crossing": 0,
        "sampled_boundary": 1,
    }


def test_mixed_categories_are_not_flagged_as_all_fallback() -> None:
    crossed = sg.box(0, 0, 100, 100)
    uncrossed = sg.box(1000, 1000, 1100, 1100)
    path = sg.LineString([(50, -20), (50, 120)])
    near_street = sg.LineString([(900, 990), (1200, 990)])  # 10 m outside
    index = _index([path, near_street])
    stats: dict[str, int] = {}
    list(
        _filter_destinations(
            [_polygon_feat(crossed), _polygon_feat(uncrossed)],
            _spec(),
            "EPSG:3857",
            "EPSG:3857",
            edge_index=index,
            policy=V1,
            stats=stats,
        )
    )
    assert stats["entry_polygons"] == 2
    assert stats["entry_crossing_polygons"] == 1
    assert stats["entry_fallback_polygons"] == 1
    assert _entry_model_all_fallback(stats) is False


def test_boundary_crossings_include_holes_and_sample_along_frontages() -> None:
    ring_park = sg.Polygon(
        SQUARE.exterior.coords, [sg.box(150, 150, 250, 250).exterior.coords]
    )
    into_courtyard = sg.LineString([(200, 100), (200, 200)])  # crosses the hole ring
    along_south = sg.LineString([(100, 0), (300, 0)])  # 200 m FRONTAGE
    pts = _boundary_crossings(_index([into_courtyard, along_south]), ring_park)
    got = sorted((round(p.x), round(p.y)) for p in pts)

    # The courtyard crossing, plus the frontage sampled every 20 m (0..200
    # inclusive = 11 points): a street along the boundary is enterable
    # anywhere along it, so reducing it to its corners would charge a walk of
    # up to half the frontage from its middle.
    assert (200, 150) in got
    frontage = [(x, y) for x, y in got if y == 0]
    assert frontage == [(x, 0) for x in range(100, 301, 20)]


def test_a_short_frontage_overlap_yields_its_two_ends() -> None:
    park = sg.box(0, 0, 100, 100)
    stub = sg.LineString([(40, 0), (50, 0)])  # 10 m, under one interval
    pts = _boundary_crossings(_index([stub]), park)
    assert sorted((round(p.x), round(p.y)) for p in pts) == [(40, 0), (50, 0)]


def test_poi_classification_counts_report_completeness() -> None:
    from ghsci.loaders.builtins.poi import classification_counts

    cat_a = SimpleNamespace(id="a")
    cat_b = SimpleNamespace(id="b")
    r1 = SimpleNamespace(element_type="node", element_id="1")
    r2 = SimpleNamespace(element_type="node", element_id="2")
    r3 = SimpleNamespace(element_type="way", element_id="3")  # matches nothing
    matches = [(cat_a, r1), (cat_b, r1), (cat_a, r2)]
    kept = [(cat_a, r1), (cat_b, r1)]  # conflation dropped r2

    assert classification_counts([r1, r2, r3], matches, kept) == {
        "matched_by_category": {"a": 2, "b": 1},
        "kept_by_category": {"a": 1, "b": 1},
        "conflation_dropped": 1,
        "unmatched_candidates": 1,
    }


def test_a_zero_gate_is_honoured_rather_than_read_as_unset() -> None:
    """0 metres is a meaningful setting, not an accident.

    These knobs are operator-tunable, and a gate of 0 means "the edge must
    actually touch the boundary" — the strict entrance semantics someone would
    reach for when revisiting the open-space question. The helper read them with
    ``or``, so ``0.0 or 30.0`` handed back the published 30 m tolerance and the
    experiment would have looked like it changed nothing.
    """
    from ghsci.indicators.builtins.accessibility import (
        _entry_gate_m,
        _entry_interval_m,
    )

    strict = replace(V0, open_space_network_gate_m=0.0, open_space_entry_interval_m=0.0)
    assert _entry_gate_m(strict) == 0.0
    assert _entry_interval_m(strict) == 0.0

    # Unset (a double with neither field) still falls back to the published
    # values, which is what the module-level constants are for.
    class _Bare:
        pass

    assert _entry_gate_m(_Bare()) == 30.0
    assert _entry_interval_m(_Bare()) == 20.0
    assert _entry_gate_m(V0) == 30.0
