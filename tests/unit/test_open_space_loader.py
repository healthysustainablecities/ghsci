"""Tier 2 — OpenSpaceLoader legacy-algorithm unit tests.

Each test pins one legacy rule on small synthetic polygons built directly in a
metric space (coordinates are metres, so ``_area_ha`` / thresholds are exact).
The loader's end-to-end derive() is covered by the Tier-3 contract test; legacy
equivalence on real data by the Tier-5 parity tests.
"""

from __future__ import annotations

import pytest
import shapely
import shapely.geometry as sg

from ghsci.loaders.builtins._open_space_def import LEGACY
from ghsci.loaders.builtins.open_space import (
    _OS,
    PUBLIC_GEOMETRY_KEY,
    OpenSpaceLoader,
    _area_ha,
    _cluster_public_aos,
    _connected_components,
    _diameter_m,
    _flag_acceptable_linear,
    _flag_morphology,
    _flag_within_public,
    _is_excluded,
    _is_included,
    _is_public_by_tags,
    _is_water_feature,
    _public_part,
    _roundness,
)

pytestmark = pytest.mark.unit

D = LEGACY


def _os(geom: object, tags: dict[str, str] | None = None, idx: int = 0) -> _OS:
    return _OS(
        element_type="way",
        element_id=str(idx),
        tags=tags or {},
        geom=geom,  # type: ignore[arg-type]
        idx=idx,
    )


# --- Inclusion / exclusion --------------------------------------------------


def test_inclusion_accepts_legacy_criteria() -> None:
    assert _is_included({"leisure": "park"}, D)
    assert _is_included({"beach": "yes"}, D)
    assert _is_included({"place": "square"}, D)
    assert _is_included({"highway": "pedestrian"}, D)
    assert _is_included({"landuse": "recreation_ground"}, D)
    assert _is_included({"boundary": "national_park"}, D)


def test_inclusion_rejects_non_open_space() -> None:
    assert not _is_included({"building": "yes"}, D)
    assert not _is_included({"highway": "primary"}, D)
    assert not _is_included({"natural": "water"}, D)  # water alone is not included


def test_exclusion_matches_legacy_mask() -> None:
    assert _is_excluded({"military": "barracks"}, D)
    assert _is_excluded({"access": "private"}, D)
    assert _is_excluded({"landuse": "industrial"}, D)
    assert not _is_excluded({"leisure": "park"}, D)


def test_localized_exclusion_matches_citywide_mask_exactly() -> None:
    """The STRtree optimization must change search cost, never topology."""
    parks = [
        ("way", "1", {"leisure": "park"}, sg.box(0, 0, 100, 100)),
        ("way", "2", {"leisure": "park"}, sg.box(200, 0, 300, 100)),
        ("way", "3", {"leisure": "park"}, sg.box(400, 0, 500, 100)),
    ]
    exclusions = [
        ("way", "10", {"access": "private"}, sg.box(25, -10, 75, 110)),
        # Envelope-disjoint from every candidate: it must never enter a local mask.
        ("way", "11", {"landuse": "industrial"}, sg.box(10_000, 0, 10_100, 100)),
        # Completely removes the third park, exercising stable output indexing.
        ("way", "12", {"access": "private"}, sg.box(390, -10, 510, 110)),
    ]
    rows = parks + exclusions
    actual = OpenSpaceLoader()._build_open_spaces(rows, D)

    mask = sg.MultiPolygon([row[3] for row in exclusions])
    expected = [park[3].difference(mask) for park in parks]
    expected = [geometry for geometry in expected if not geometry.is_empty]

    assert len(actual) == len(expected) == 2
    assert [space.idx for space in actual] == [0, 1]
    assert all(
        shapely.normalize(space.geom).wkb == shapely.normalize(geometry).wkb
        for space, geometry in zip(actual, expected, strict=True)
    )


# --- Water + public-access predicates --------------------------------------


def test_water_feature_flag() -> None:
    assert _is_water_feature({"natural": "water"}, D)
    assert _is_water_feature({"waterway": "stream"}, D)
    assert _is_water_feature({"leisure": "swimming_pool"}, D)
    assert _is_water_feature({"sport": "swimming"}, D)
    assert not _is_water_feature({"leisure": "park"}, D)


def test_public_by_tags_legacy_rules() -> None:
    # A plain park is public.
    assert _is_public_by_tags({"leisure": "park"}, water_feature=False, d=D)
    # Garden / school / golf / water are NOT public.
    assert not _is_public_by_tags({"leisure": "garden"}, water_feature=False, d=D)
    assert not _is_public_by_tags(
        {"leisure": "park", "amenity": "school"}, water_feature=False, d=D
    )
    assert not _is_public_by_tags(
        {"leisure": "park", "golf": "fairway"}, water_feature=False, d=D
    )
    assert not _is_public_by_tags({"leisure": "park"}, water_feature=True, d=D)


# --- roundness / diameter geometry ------------------------------------------


def test_roundness_is_area_over_mbc_area() -> None:
    # Legacy roundness = area / min-bounding-circle area. For a square it is
    # 2/pi ~= 0.6366, NOT the isoperimetric quotient.
    sq = sg.box(0, 0, 100, 100)
    assert abs(_roundness(sq) - (2.0 / 3.141592653589793)) < 0.01
    assert _area_ha(sq) == 1.0  # 100m x 100m = 1 ha
    # A 1000m x 6m sliver is far from round.
    sliver = sg.box(0, 0, 1000, 6)
    assert _roundness(sliver) < 0.05
    assert _diameter_m(sliver) > 990  # ~ the long diagonal


# --- The singular linear_feature OR-rule (the legacy-vs-v2 difference) -------


def test_linear_or_rule_flags_small_round_waterway() -> None:
    """A SMALL, round-ish waterway polygon IS flagged linear via the legacy OR
    (waterway present), even though it is not long-and-thin. (v2's AND would
    have kept it — the whole reason for this rewrite.)"""
    small_round = _os(sg.Point(0, 0).buffer(30), {"waterway": "riverbank"})
    _flag_morphology([small_round], D)
    assert small_round.linear_feature is True


def test_linear_or_rule_flags_long_thin_non_water() -> None:
    long_thin = _os(sg.box(0, 0, 1000, 6), {"leisure": "park"})
    _flag_morphology([long_thin], D)
    assert long_thin.linear_feature is True  # size_thin branch


def test_linear_rule_keeps_compact_park() -> None:
    park = _os(sg.box(0, 0, 200, 180), {"leisure": "park"})
    _flag_morphology([park], D)
    assert park.linear_feature is False


# --- acceptable_linear_feature re-acceptance --------------------------------


def test_acceptable_linear_within_real_park() -> None:
    park = _os(sg.box(0, 0, 2000, 2000), {"leisure": "park"}, idx=0)
    sliver = _os(sg.box(500, 500, 1500, 506), {"waterway": "stream"}, idx=1)
    spaces = [park, sliver]
    _flag_morphology(spaces, D)
    assert park.linear_feature is False
    assert sliver.linear_feature is True
    _flag_acceptable_linear(spaces, D)
    assert sliver.acceptable_linear is True  # fully within a non-linear park


def test_isolated_linear_canal_not_accepted() -> None:
    canal = _os(sg.box(0, 0, 1000, 6), {"waterway": "canal"}, idx=0)
    spaces = [canal]
    _flag_morphology(spaces, D)
    assert canal.linear_feature is True
    _flag_acceptable_linear(spaces, D)
    assert canal.acceptable_linear is False  # no non-linear neighbour


def test_acceptable_linear_strong_areal_overlap() -> None:
    park = _os(sg.box(0, 0, 400, 400), {"leisure": "park"}, idx=0)
    # A linear feature (diameter < 800 m so the diameter-gated branch fires)
    # with > 20% of its area inside the park: 350/650 of its length overlaps.
    sliver = _os(sg.box(50, 100, 700, 110), {"waterway": "stream"}, idx=1)
    spaces = [park, sliver]
    _flag_morphology(spaces, D)
    assert sliver.linear_feature is True
    assert sliver.diameter_m < D.accept_diameter_m
    _flag_acceptable_linear(spaces, D)
    assert sliver.acceptable_linear is True


# --- within_public corrections ----------------------------------------------


def test_within_public_marks_private_inside_public() -> None:
    park = _os(sg.box(0, 0, 1000, 1000), {"leisure": "park"}, idx=0)
    courtyard = _os(sg.box(400, 400, 600, 600), {"leisure": "garden"}, idx=1)
    spaces = [park, courtyard]
    _flag_morphology(spaces, D)
    assert park.public_access is True
    assert courtyard.public_access is False  # garden not public
    _flag_within_public(spaces)
    assert courtyard.within_public is True


def test_public_inside_truly_private_is_demoted() -> None:
    private = _os(sg.box(0, 0, 1000, 1000), {"leisure": "garden"}, idx=0)
    inner = _os(sg.box(400, 400, 600, 600), {"leisure": "park"}, idx=1)
    spaces = [private, inner]
    _flag_morphology(spaces, D)
    assert inner.public_access is True
    _flag_within_public(spaces)
    assert inner.public_access is False  # demoted: inside a truly private area


# --- clustering + emission filter -------------------------------------------


def test_connected_components_groups_touching() -> None:
    a = sg.box(0, 0, 10, 10)
    b = sg.box(10, 0, 20, 10)  # touches a
    c = sg.box(100, 100, 110, 110)  # disjoint
    comps = _connected_components([a, b, c])
    sizes = sorted(len(x) for x in comps)
    assert sizes == [1, 2]


def test_cluster_dissolves_touching_public_parks_into_one_aos() -> None:
    p1 = _os(sg.box(0, 0, 200, 200), {"leisure": "park"}, idx=0)
    p2 = _os(sg.box(200, 0, 400, 200), {"leisure": "park"}, idx=1)  # touches p1
    p3 = _os(sg.box(5000, 5000, 5200, 5200), {"leisure": "park"}, idx=2)  # far
    spaces = [p1, p2, p3]
    _flag_morphology(spaces, D)
    _flag_acceptable_linear(spaces, D)
    _flag_within_public(spaces)
    aos = _cluster_public_aos(spaces, D)
    # p1+p2 dissolve into one AOS; p3 is its own → 2 AOS total.
    assert len(aos) == 2
    sizes = sorted(len(a.members) for a in aos)
    assert sizes == [1, 2]


def test_a_park_with_a_school_plot_inside_keeps_its_public_part() -> None:
    """Legacy's ``geom_public``: where legacy measures the park's NDVI."""
    park = _os(sg.box(0, 0, 400, 400), {"leisure": "park"}, idx=0)
    plot = _os(
        sg.box(100, 100, 200, 200), {"leisure": "park", "amenity": "school"}, idx=1
    )
    spaces = [park, plot]
    _flag_morphology(spaces, D)
    _flag_acceptable_linear(spaces, D)
    _flag_within_public(spaces)
    (aos,) = _cluster_public_aos(spaces, D)
    assert len(aos.members) == 2
    assert aos.public_geom.equals(park.geom)
    # the plot lies inside the park, so the public part is the whole area: no key
    assert _public_part(aos, sg.box(0, 0, 400, 400), "EPSG:32628") == {}
    # an area whose public members cover less than the whole does carry it
    wider = sg.box(0, 0, 500, 400)
    kept = _public_part(aos, wider, "EPSG:32628")
    assert list(kept) == [PUBLIC_GEOMETRY_KEY]
    back = shapely.from_wkb(bytes.fromhex(kept[PUBLIC_GEOMETRY_KEY]))
    assert back.area < 1e-3  # degrees: stored in EPSG:4326 like the feature


def test_tiny_public_area_below_threshold_not_emitted() -> None:
    # 5m x 1m = 5 m^2 = 0.0005 ha < min_public_ha (0.001 ha = 10 m^2).
    tiny = _os(sg.box(0, 0, 5, 1), {"leisure": "park"}, idx=0)
    spaces = [tiny]
    _flag_morphology(spaces, D)
    _flag_acceptable_linear(spaces, D)
    _flag_within_public(spaces)
    aos = _cluster_public_aos(spaces, D)
    assert aos == []


def test_private_and_water_produce_no_public_aos() -> None:
    private = _os(sg.box(0, 0, 300, 300), {"leisure": "garden"}, idx=0)
    water = _os(sg.box(1000, 1000, 1300, 1300), {"natural": "water"}, idx=1)
    spaces = [private]  # water fails inclusion upstream; private is not public
    _flag_morphology(spaces, D)
    _flag_acceptable_linear(spaces, D)
    _flag_within_public(spaces)
    assert _cluster_public_aos(spaces, D) == []
    assert not _is_included(water.tags, D)
