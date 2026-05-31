"""Tier 2 — OpenSpaceLoader cascade stages.

Each stage is exercised independently via its registered helper; the
end-to-end backend round-trip lives in
``tests/contract/test_open_space_loader_contract.py``."""

from __future__ import annotations

from pathlib import Path

import pytest
import shapely.geometry as sg
import yaml

from ghsci.loaders.builtins.open_space import (
    _AccessCascadeConfig,
    _area_hectares,
    _AttributesConfig,
    _Candidate,
    _ClusteringConfig,
    _has_water_feature,
    _LinearFilterConfig,
    _load_cascade,
    _mbc_area_hectares,
    _roundness,
    _stage_attributes,
    _stage_clustering,
    _stage_hard_exclusion,
    _stage_inclusion,
    _stage_linear_feature_filter,
    _stage_public_access_cascade,
    _stage_water_subtraction,
    _WaterSubtractionConfig,
)
from ghsci.loaders.taxonomies.match_expression import (
    And,
    Or,
    TagEq,
    TagIn,
    TagNotIn,
    TagPresent,
)


def _cand(
    *,
    element_id: str,
    tags: dict[str, str],
    geom: sg.base.BaseGeometry,
    element_type: str = "way",
) -> _Candidate:
    return _Candidate(
        element_type=element_type,
        element_id=element_id,
        tags=tags,
        geometry=geom,
    )


# ---------------------------------------------------------------------
# Stage: inclusion / hard_exclusion (declarative MatchExpression).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_inclusion_keeps_candidates_matching_rule() -> None:
    rule = Or(clauses=[TagPresent(key="leisure"), TagEq(key="place", value="square")])
    inputs = [
        _cand(element_id="1", tags={"leisure": "park"}, geom=sg.box(0, 0, 1, 1)),
        _cand(element_id="2", tags={"highway": "residential"}, geom=sg.box(2, 2, 3, 3)),
        _cand(element_id="3", tags={"place": "square"}, geom=sg.box(4, 4, 5, 5)),
    ]
    out = _stage_inclusion(inputs, rule)
    assert {c.element_id for c in out} == {"1", "3"}


@pytest.mark.unit
def test_hard_exclusion_drops_candidates_matching_rule() -> None:
    rule = TagIn(key="access", values=["private", "no", "staff"])
    inputs = [
        _cand(element_id="1", tags={"leisure": "park"}, geom=sg.box(0, 0, 1, 1)),
        _cand(
            element_id="2",
            tags={"leisure": "park", "access": "private"},
            geom=sg.box(0, 0, 1, 1),
        ),
    ]
    out = _stage_hard_exclusion(inputs, rule)
    assert {c.element_id for c in out} == {"1"}


@pytest.mark.unit
def test_hard_exclusion_with_none_rule_passes_through() -> None:
    inputs = [_cand(element_id="1", tags={}, geom=sg.box(0, 0, 1, 1))]
    out = _stage_hard_exclusion(inputs, None)
    assert out == inputs


# ---------------------------------------------------------------------
# Stage: public_access_cascade (OA / RA / XA classification).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_access_cascade_assigns_oa_when_open_rule_matches() -> None:
    cfg = _AccessCascadeConfig(
        open_access=And(
            clauses=[
                TagNotIn(key="amenity", values=["school", "hospital"]),
                TagNotIn(key="leisure", values=["golf_course"]),
            ]
        ),
    )
    cand = _cand(element_id="1", tags={"leisure": "park"}, geom=sg.box(0, 0, 1, 1))
    [out] = _stage_public_access_cascade([cand], cfg)
    assert out.pub_access == "OA"


@pytest.mark.unit
def test_access_cascade_assigns_ra_when_restricted_matches() -> None:
    cfg = _AccessCascadeConfig(
        open_access=TagNotIn(key="access", values=["permissive"]),
        restricted_access=TagEq(key="access", value="permissive"),
    )
    cand = _cand(
        element_id="1",
        tags={"leisure": "park", "access": "permissive"},
        geom=sg.box(0, 0, 1, 1),
    )
    [out] = _stage_public_access_cascade([cand], cfg)
    assert out.pub_access == "RA"


@pytest.mark.unit
def test_access_cascade_assigns_xa_when_no_rule_matches() -> None:
    cfg = _AccessCascadeConfig(
        open_access=TagNotIn(key="amenity", values=["school"]),
    )
    cand = _cand(
        element_id="1",
        tags={"leisure": "park", "amenity": "school"},
        geom=sg.box(0, 0, 1, 1),
    )
    [out] = _stage_public_access_cascade([cand], cfg)
    assert out.pub_access == "XA"


# ---------------------------------------------------------------------
# Stage: water_subtraction (ST_Difference against water polygons).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_water_subtraction_clips_lake_out_of_park() -> None:
    park = sg.box(0, 0, 0.0010, 0.0010)
    lake = sg.box(0, 0, 0.0005, 0.0005)  # bottom-left quadrant
    park_cand = _cand(element_id="P", tags={"leisure": "park"}, geom=park)
    lake_cand = _cand(element_id="L", tags={"natural": "water"}, geom=lake)

    cfg = _WaterSubtractionConfig(tags={"natural": ["water", "wetland"]})
    out = _stage_water_subtraction(
        [park_cand], cfg, all_features=[park_cand, lake_cand]
    )
    assert len(out) == 1
    # Park area is now 1.0e-6 deg² minus 0.25e-6 deg² (lake) =
    # 0.75e-6 deg² — verify by area_hectares.
    park_after = out[0].geometry
    lake_geom = lake
    assert park_after.area == pytest.approx(park.area - lake_geom.area, rel=1e-9)


@pytest.mark.unit
def test_water_subtraction_drops_polygon_completely_inside_water() -> None:
    park = sg.box(0, 0, 0.0005, 0.0005)
    lake = sg.box(0, 0, 0.0010, 0.0010)  # encloses the park
    park_cand = _cand(element_id="P", tags={"leisure": "park"}, geom=park)
    lake_cand = _cand(element_id="L", tags={"natural": "water"}, geom=lake)
    cfg = _WaterSubtractionConfig(tags={"natural": ["water"]})
    out = _stage_water_subtraction(
        [park_cand], cfg, all_features=[park_cand, lake_cand]
    )
    assert out == []


# ---------------------------------------------------------------------
# Stage: linear_feature_filter (drop long-thin water polygons).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_linear_filter_drops_long_thin_riverbank() -> None:
    # 1 km long, 5 m wide riverbank ≈ 0.5 ha, very low roundness.
    long_thin = sg.box(0, 0, 0.01, 0.00005)
    cand = _cand(
        element_id="R",
        tags={"waterway": "river"},
        geom=long_thin,
    )
    cfg = _LinearFilterConfig(
        area_ha_threshold=0.0001,  # so the size gate trips
        roundness_threshold=0.25,
        tags=Or(clauses=[TagPresent(key="waterway")]),
    )
    out = _stage_linear_feature_filter([cand], cfg)
    assert out == []


@pytest.mark.unit
def test_linear_filter_keeps_round_park_with_river_tag() -> None:
    # A roundish park that happens to have waterway=stream — should
    # NOT be dropped because it's not long-thin.
    round_park = sg.Point(0, 0).buffer(0.001)  # ~circle
    cand = _cand(
        element_id="P",
        tags={"leisure": "park", "waterway": "stream"},
        geom=round_park,
    )
    cfg = _LinearFilterConfig(
        area_ha_threshold=0.0001,
        roundness_threshold=0.25,
        tags=Or(clauses=[TagPresent(key="waterway")]),
    )
    out = _stage_linear_feature_filter([cand], cfg)
    # Roundness of circle is close to 1, so size_thin is False → kept.
    assert len(out) == 1


# ---------------------------------------------------------------------
# Stage: attributes (compute area_ha, roundness, etc.)
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_attributes_computes_area_and_roundness() -> None:
    # 100 m × 100 m square at lat=0 ≈ 1 hectare.
    deg_per_100m = 100.0 / 111_320.0
    park = sg.box(0, 0, deg_per_100m, deg_per_100m)
    cand = _cand(element_id="P", tags={"leisure": "park"}, geom=park)
    cfg = _AttributesConfig(
        compute=[
            "area_ha",
            "roundness",
            "min_bounding_circle_area",
            "water_feature_flag",
        ]
    )
    [out] = _stage_attributes([cand], cfg)
    assert 0.95 < out.attributes["area_ha"] < 1.05
    # Square: 4πA / P² ≈ 0.785
    assert 0.7 < out.attributes["roundness"] < 0.85
    # Bounding circle of a square has area ≈ π/2 × side² → ratio ~1.57
    assert out.attributes["min_bounding_circle_area_ha"] >= out.attributes["area_ha"]
    assert out.attributes["water_feature"] is False


@pytest.mark.unit
def test_attributes_water_feature_flag() -> None:
    cfg = _AttributesConfig(compute=["water_feature_flag"])
    cand_lake = _cand(
        element_id="L", tags={"natural": "water"}, geom=sg.box(0, 0, 1, 1)
    )
    [out] = _stage_attributes([cand_lake], cfg)
    assert out.attributes["water_feature"] is True


@pytest.mark.unit
def test_attributes_unknown_helper_raises_clear_error() -> None:
    cfg = _AttributesConfig(compute=["bogus_attribute"])
    with pytest.raises(ValueError, match="bogus_attribute"):
        _stage_attributes(
            [_cand(element_id="X", tags={}, geom=sg.box(0, 0, 1, 1))], cfg
        )


# ---------------------------------------------------------------------
# Stage: clustering (merge touching/overlapping polygons).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_clustering_merges_touching_polygons() -> None:
    a = sg.box(0, 0, 1, 1)
    b = sg.box(1, 0, 2, 1)  # touches `a` along the edge x=1
    cand_a = _cand(element_id="A", tags={"leisure": "park"}, geom=a)
    cand_b = _cand(element_id="B", tags={"leisure": "park"}, geom=b)
    cand_a.pub_access = "OA"
    cand_b.pub_access = "OA"
    cfg = _ClusteringConfig(method="cluster_within", eps_m=0.0, group_by=[])
    out = _stage_clustering([cand_a, cand_b], cfg)
    # Two polygons sharing an edge → unary_union → 1 polygon.
    assert len(out) == 1
    assert out[0].geometry.area == pytest.approx(2.0)


@pytest.mark.unit
def test_clustering_respects_group_by_pub_access() -> None:
    """v2 default: only same-pub_access polygons cluster. Public park
    glued to private golf course stays as two distinct features."""
    public_park = sg.box(0, 0, 1, 1)
    private_golf = sg.box(1, 0, 2, 1)
    pub = _cand(element_id="P", tags={"leisure": "park"}, geom=public_park)
    pub.pub_access = "OA"
    priv = _cand(element_id="G", tags={"leisure": "golf_course"}, geom=private_golf)
    priv.pub_access = "XA"
    cfg = _ClusteringConfig(method="cluster_within", eps_m=0.0, group_by=["pub_access"])
    out = _stage_clustering([pub, priv], cfg)
    assert len(out) == 2
    pub_accesses = {c.pub_access for c in out}
    assert pub_accesses == {"OA", "XA"}


@pytest.mark.unit
def test_clustering_method_none_passes_through() -> None:
    a = sg.box(0, 0, 1, 1)
    b = sg.box(1, 0, 2, 1)
    inputs = [
        _cand(element_id="A", tags={}, geom=a),
        _cand(element_id="B", tags={}, geom=b),
    ]
    cfg = _ClusteringConfig(method="none", eps_m=0.0, group_by=[])
    out = _stage_clustering(inputs, cfg)
    assert len(out) == 2


# ---------------------------------------------------------------------
# Geometric helpers.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_area_hectares_matches_known_size() -> None:
    deg_per_100m = 100.0 / 111_320.0
    sq_100m = sg.box(0, 0, deg_per_100m, deg_per_100m)
    # 100m × 100m at lat=0 is exactly 1 ha.
    assert _area_hectares(sq_100m) == pytest.approx(1.0, rel=0.01)


@pytest.mark.unit
def test_roundness_circle_close_to_one() -> None:
    circle = sg.Point(0, 0).buffer(1.0, quad_segs=128)
    assert _roundness(circle) == pytest.approx(1.0, abs=0.01)


@pytest.mark.unit
def test_roundness_thin_rectangle_close_to_zero() -> None:
    thin = sg.box(0, 0, 100, 1)  # 100:1 aspect ratio
    assert _roundness(thin) < 0.05


@pytest.mark.unit
def test_mbc_area_at_least_polygon_area() -> None:
    poly = sg.box(0, 0, 0.001, 0.001)
    mbc = _mbc_area_hectares(poly)
    actual = _area_hectares(poly)
    assert mbc >= actual


@pytest.mark.unit
def test_water_feature_flag_handles_natural_water() -> None:
    assert _has_water_feature({"natural": "water"}) is True
    assert _has_water_feature({"natural": "wetland"}) is True
    assert _has_water_feature({"waterway": "stream"}) is True
    assert _has_water_feature({"leisure": "park"}) is False


# ---------------------------------------------------------------------
# Cascade config loading (both packaged YAMLs + overlay).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_v2_yaml_loads_with_attrs_before_cluster() -> None:
    cascade = _load_cascade(base_taxonomy="v2", overlay_path=None)
    assert cascade.taxonomy == "os-open-greenspace + pad-us"
    assert "public_park_or_garden" in [k.id for k in cascade.kinds]
    assert cascade.stage_order.index("attributes") < cascade.stage_order.index(
        "clustering"
    )


@pytest.mark.unit
def test_legacy_yaml_loads_with_cluster_before_attrs() -> None:
    cascade = _load_cascade(base_taxonomy="legacy_v0", overlay_path=None)
    assert cascade.taxonomy == "ghsci-v0"
    [aos] = cascade.kinds
    assert aos.id == "aos"
    assert aos.function_override == "public_park_or_garden"
    # Bit-exact legacy stage ordering.
    assert cascade.stage_order.index("clustering") < cascade.stage_order.index(
        "attributes"
    )
    # Legacy is binary OA/XA — restricted_access is empty.
    assert aos.public_access_cascade is not None
    ra = aos.public_access_cascade.restricted_access
    # An empty Or(clauses=[]) → matches() returns False → never RA.
    assert ra is not None
    cand_with_anything = {"leisure": "park", "access": "permissive"}
    assert ra.matches(cand_with_anything) is False


@pytest.mark.unit
def test_overlay_replaces_kind_by_id(tmp_path: Path) -> None:
    """Overlay kinds with the same id REPLACE the base entry —
    mirrors PoiLoader overlay semantics."""
    overlay = {
        "schema_version": "1.0",
        "taxonomy": "test",
        "stage_order": ["inclusion"],
        "kinds": [
            {
                "id": "public_park_or_garden",
                "label": "Operator-overridden park",
                "inclusion": {
                    "type": "tag_eq",
                    "key": "leisure",
                    "value": "park",
                },
            }
        ],
    }
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(yaml.safe_dump(overlay))
    cascade = _load_cascade(base_taxonomy="v2", overlay_path=overlay_path)
    [park] = [k for k in cascade.kinds if k.id == "public_park_or_garden"]
    assert park.label == "Operator-overridden park"


@pytest.mark.unit
def test_legacy_replication_preserves_30_line_public_access_cascade() -> None:
    """The legacy v0 NOT-IN cascade has 11 keys
    (amenity/leisure/building/area/natural/recreation_ground/sport/
    access/tourism/garden:type/golf). Lossless port = same count."""
    cascade = _load_cascade(base_taxonomy="legacy_v0", overlay_path=None)
    [aos] = cascade.kinds
    assert aos.public_access_cascade is not None
    open_access = aos.public_access_cascade.open_access
    # The v0 NOT-IN list is conjoined under `and`. Count clauses.
    assert hasattr(open_access, "clauses"), (
        "legacy open_access should be And(clauses=[...])"
    )
    # 10 tag_not_in + 1 tag_not_present = 11 sub-clauses.
    assert len(open_access.clauses) == 11


# ---------------------------------------------------------------------
# Codex slice-5 review #1 + #2 regressions.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_clustering_with_eps_does_not_inflate_geometry_area() -> None:
    """Codex slice-5 review #1 (HIGH): when ``eps_m > 0`` is used to
    catch near-adjacent polygons, the buffer must NOT inflate the
    emitted geometry. Two polygons separated by a 5 m gap should
    cluster (because eps_m=10 catches them) but the merged area
    must equal the sum of the originals — NOT sum + 4×eps×perimeter."""
    # 10m × 10m squares at lat=0, separated by 5m on the x-axis.
    deg_per_10m = 10.0 / 111_320.0
    deg_per_5m = 5.0 / 111_320.0
    a = sg.box(0, 0, deg_per_10m, deg_per_10m)
    b = sg.box(deg_per_10m + deg_per_5m, 0, 2 * deg_per_10m + deg_per_5m, deg_per_10m)

    cand_a = _cand(element_id="A", tags={"leisure": "park"}, geom=a)
    cand_b = _cand(element_id="B", tags={"leisure": "park"}, geom=b)
    cand_a.pub_access = "OA"
    cand_b.pub_access = "OA"

    # eps_m=10 catches the 5m gap — without inflation the merged
    # geometry should be a MultiPolygon (the un-buffered originals
    # don't actually touch).
    cfg = _ClusteringConfig(method="cluster_within", eps_m=10.0, group_by=[])
    out = _stage_clustering([cand_a, cand_b], cfg)

    # The merged output's total area equals the sum of the
    # originals — proves no inflation. Sum is 200 m² ≈ 0.02 ha.
    total_area = sum(_area_hectares(c.geometry) for c in out)
    expected = _area_hectares(a) + _area_hectares(b)
    assert total_area == pytest.approx(expected, rel=0.01), (
        f"clustering inflated geometry area: got {total_area} ha, "
        f"expected {expected} ha. eps_m must only drive connectivity, "
        "not inflate the emitted geometry."
    )


@pytest.mark.unit
def test_clustering_recomputes_area_ha_after_merge() -> None:
    """Codex slice-5 review #2 (HIGH): when two adjacent parks both
    pre-computed area_ha = 1.0 then cluster, the merged row's
    area_ha MUST equal the merged geometry's area (~2.0), NOT the
    first member's pre-merge value (1.0). Stale attributes would
    cause downstream ≥1.5 ha gates to drop a valid 2.0 ha cluster."""
    # Two ~1 ha squares touching along x=deg_per_100m.
    deg_per_100m = 100.0 / 111_320.0
    a = sg.box(0, 0, deg_per_100m, deg_per_100m)
    b = sg.box(deg_per_100m, 0, 2 * deg_per_100m, deg_per_100m)
    cand_a = _cand(element_id="A", tags={"leisure": "park"}, geom=a)
    cand_a.pub_access = "OA"
    cand_a.attributes = {"area_ha": _area_hectares(a)}
    cand_b = _cand(element_id="B", tags={"leisure": "park"}, geom=b)
    cand_b.pub_access = "OA"
    cand_b.attributes = {"area_ha": _area_hectares(b)}

    # Sanity: pre-cluster, each is ~1 ha.
    assert cand_a.attributes["area_ha"] == pytest.approx(1.0, rel=0.01)

    cfg = _ClusteringConfig(method="cluster_within", eps_m=0.0, group_by=[])
    out = _stage_clustering([cand_a, cand_b], cfg)

    # 1 cluster (touching merge), and its area_ha is the post-merge
    # value (~2 ha), not the pre-merge first-member value (~1 ha).
    assert len(out) == 1
    merged_area = out[0].attributes["area_ha"]
    assert merged_area == pytest.approx(2.0, rel=0.01), (
        f"clustered row carries stale pre-cluster area_ha={merged_area}; "
        "must recompute against the post-merge geometry."
    )


@pytest.mark.unit
def test_water_subtraction_recomputes_area_ha() -> None:
    """Same staleness invariant as clustering: water_subtraction
    that actually clips a polygon must refresh area_ha so the
    indicator gate reads the post-clip value."""
    # 100m × 100m park, 50m × 50m lake bottom-left = 25% water.
    deg_per_100m = 100.0 / 111_320.0
    deg_per_50m = 50.0 / 111_320.0
    park = sg.box(0, 0, deg_per_100m, deg_per_100m)
    lake = sg.box(0, 0, deg_per_50m, deg_per_50m)
    park_cand = _cand(element_id="P", tags={"leisure": "park"}, geom=park)
    park_cand.attributes = {"area_ha": _area_hectares(park)}  # pre-clip ~1.0
    lake_cand = _cand(element_id="L", tags={"natural": "water"}, geom=lake)
    cfg = _WaterSubtractionConfig(tags={"natural": ["water"]})
    [out] = _stage_water_subtraction(
        [park_cand], cfg, all_features=[park_cand, lake_cand]
    )
    # 1.0 ha − 0.25 ha = 0.75 ha after clip.
    assert out.attributes["area_ha"] == pytest.approx(0.75, rel=0.01)


# ---------------------------------------------------------------------
# Codex slice-5 review round 2 regressions.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_eps_cluster_with_disconnected_originals_emits_one_multipolygon() -> None:
    """Codex slice-5 round 2 #1 (HIGH): when eps_m bridges two
    polygons that don't actually touch, the cluster MUST emit ONE
    feature with a multipart geometry — NOT two features sharing
    the same element_id (which corrupts source_record_ref /
    feature_id and breaks the writer's identity contract)."""
    deg_per_10m = 10.0 / 111_320.0
    deg_per_5m = 5.0 / 111_320.0
    a = sg.box(0, 0, deg_per_10m, deg_per_10m)
    b = sg.box(deg_per_10m + deg_per_5m, 0, 2 * deg_per_10m + deg_per_5m, deg_per_10m)
    cand_a = _cand(element_id="A", tags={"leisure": "park"}, geom=a)
    cand_b = _cand(element_id="B", tags={"leisure": "park"}, geom=b)
    cand_a.pub_access = "OA"
    cand_b.pub_access = "OA"
    cfg = _ClusteringConfig(method="cluster_within", eps_m=10.0, group_by=[])
    out = _stage_clustering([cand_a, cand_b], cfg)

    assert len(out) == 1, (
        f"eps cluster of disconnected originals must emit ONE feature "
        f"(not {len(out)} with duplicate element_ids)"
    )
    # Geometry is multipart since originals don't touch.
    assert out[0].geometry.geom_type in ("MultiPolygon", "GeometryCollection")
    # Identity is deterministic — lowest element_id wins.
    assert out[0].element_id == "A"


@pytest.mark.unit
def test_clustering_picks_absorbing_member_by_lowest_element_id() -> None:
    """Cluster identity (and therefore source_record_ref + feature_id)
    must be deterministic across re-applies regardless of input order."""
    a = sg.box(0, 0, 1, 1)
    b = sg.box(1, 0, 2, 1)  # touches a
    # Insert in `b, a` order — the chosen absorbing must still be `a`
    # because it has the lower element_id.
    cand_b = _cand(element_id="b_id", tags={"leisure": "park"}, geom=b)
    cand_a = _cand(element_id="a_id", tags={"leisure": "park"}, geom=a)
    cand_a.pub_access = cand_b.pub_access = "OA"
    cfg = _ClusteringConfig(method="cluster_within", eps_m=0.0, group_by=[])
    out = _stage_clustering([cand_b, cand_a], cfg)
    assert len(out) == 1
    assert out[0].element_id == "a_id"


@pytest.mark.unit
def test_connected_components_scales_to_thousands_of_disjoint_polygons() -> None:
    """Codex slice-5 round 2 #2 (HIGH): the all-pairs O(n²) connectivity
    check would hang at city scale (50k polygons → 1.25B predicates).
    With the STRtree spatial index, 1k disjoint polygons must complete
    in well under a second."""
    import time

    from ghsci.loaders.builtins.open_space import _connected_components

    # 1000 disjoint 1×1 squares in a 32×32 grid (each at integer
    # offsets so none touch).
    geoms = [
        sg.box(x * 2, y * 2, x * 2 + 1, y * 2 + 1) for x in range(32) for y in range(32)
    ][:1000]

    start = time.perf_counter()
    components = _connected_components(geoms)
    elapsed = time.perf_counter() - start

    assert len(components) == 1000  # all disjoint → 1000 components
    assert elapsed < 2.0, (
        f"_connected_components took {elapsed:.2f}s on 1000 disjoint "
        "polygons — STRtree index regressed to O(n²)?"
    )


@pytest.mark.unit
def test_clustering_deterministic_under_namespace_collision() -> None:
    """Codex slice-5 round-3 #1 (MEDIUM): a ``way/123`` and a
    ``relation/123`` clustering together must select a deterministic
    absorbing regardless of input order — sorting by element_id
    alone ties on the numeric "123" and falls back to input order.
    Sort key must be the full ``(element_type, element_id)``."""
    a = sg.box(0, 0, 1, 1)
    b = sg.box(1, 0, 2, 1)  # touches a
    way_member = _cand(
        element_id="123", tags={"leisure": "park"}, geom=a, element_type="way"
    )
    relation_member = _cand(
        element_id="123", tags={"leisure": "park"}, geom=b, element_type="relation"
    )
    way_member.pub_access = relation_member.pub_access = "OA"
    cfg = _ClusteringConfig(method="cluster_within", eps_m=0.0, group_by=[])

    # Forward order — way comes first.
    out_fwd = _stage_clustering([way_member, relation_member], cfg)
    # Reversed order — relation comes first.
    out_rev = _stage_clustering([relation_member, way_member], cfg)

    # Both must pick the same absorbing — the lexicographically
    # smaller (element_type, element_id) tuple, which is
    # ("relation", "123") < ("way", "123").
    assert len(out_fwd) == 1
    assert len(out_rev) == 1
    assert out_fwd[0].element_type == out_rev[0].element_type == "relation"
    assert out_fwd[0].element_id == out_rev[0].element_id == "123"


@pytest.mark.unit
def test_clustering_mixed_type_no_id_collision_keeps_lower_element_id() -> None:
    """Codex slice-5 round-4 #1 (MEDIUM): when element_ids DON'T
    collide (e.g. way/1 + relation/999), the cluster's absorbing
    should be the lower element_id (way/1) — element_type must
    only be used as a tie-break, not the primary sort key.
    Otherwise mixed-type clusters from v0 migrations get
    gratuitously re-keyed (different source_record_ref +
    feature_id from any prior apply)."""
    a = sg.box(0, 0, 1, 1)
    b = sg.box(1, 0, 2, 1)  # touches a
    way_member = _cand(
        element_id="1", tags={"leisure": "park"}, geom=a, element_type="way"
    )
    relation_member = _cand(
        element_id="999",
        tags={"leisure": "park"},
        geom=b,
        element_type="relation",
    )
    way_member.pub_access = relation_member.pub_access = "OA"
    cfg = _ClusteringConfig(method="cluster_within", eps_m=0.0, group_by=[])

    # Both insertion orders pick way/1 because "1" < "999" (lex).
    for inputs in ([way_member, relation_member], [relation_member, way_member]):
        out = _stage_clustering(inputs, cfg)
        assert len(out) == 1
        assert out[0].element_type == "way", (
            "mixed-type cluster with non-colliding ids must pick by "
            "element_id, not element_type — element_type is tie-break only"
        )
        assert out[0].element_id == "1"


# ---- F3: OpenSpaceLoader.source_fingerprint ------------------------------


@pytest.mark.unit
def test_open_space_source_fingerprint_tracks_overlay(tmp_path: Path) -> None:
    from ghsci.loaders.builtins.open_space import OpenSpaceLoader

    overlay = tmp_path / "overlay.yml"
    overlay.write_bytes(b"overlay v1")
    fp1 = OpenSpaceLoader.source_fingerprint({"overlay_path": str(overlay)})
    overlay.write_bytes(b"overlay v2")
    assert OpenSpaceLoader.source_fingerprint({"overlay_path": str(overlay)}) != fp1


@pytest.mark.unit
def test_open_space_source_fingerprint_constant_without_overlay() -> None:
    from ghsci.loaders.builtins.open_space import OpenSpaceLoader

    fp = OpenSpaceLoader.source_fingerprint({})
    assert isinstance(fp, str) and fp
    assert fp == OpenSpaceLoader.source_fingerprint({"overlay_path": None})
