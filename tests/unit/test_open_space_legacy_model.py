"""Tier 2 — areas of open space made from OSM the way legacy GHSCI's import presents it
(``osm_model="legacy"``).

Legacy reads OSM through osm2pgsql into a polygon table with one row per outer ring,
fills only the columns of osm2pgsql's default style, measures roundness against
PostGIS's 192-sided bounding-circle polygon, clusters polygons within 1 mm, and, by a
join on identical geometry, loses any polygon the exclusion mask left in several
parts. ghsci's own model keeps one polygon per element, every tag, the true circle,
touching-only clusters and every part. These tests pin each, and what the
difference does to an area, its reference, and the large-open-space test.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely
import shapely.geometry as sg

from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins import _open_space_def as osdef
from ghsci.loaders.builtins import open_space as om
from ghsci.loaders.types import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    LoaderContext,
    ProjectId,
)
from tests.unit.test_open_space_surface import (
    _lonlat_box,
    _osm_upstream,
    _write_osm,
)
from tests.unit.test_sample_point_loader import _make_region_upstream_box

pytestmark = pytest.mark.unit

D = osdef.LEGACY
PARK = {"leisure": "park"}


def _flags(
    rows: list[tuple[str, str, dict[str, str], Any]], *, legacy: bool
) -> list[om._OS]:
    loader = om.OpenSpaceLoader()
    spaces = loader._build_open_spaces(rows, D, legacy=legacy)  # noqa: SLF001
    om._flag_morphology(spaces, D, legacy=legacy)  # noqa: SLF001
    om._flag_acceptable_linear(spaces, D)  # noqa: SLF001
    om._flag_within_public(spaces)  # noqa: SLF001
    return spaces


def _hair_rect(w: float, x0: float = 0.0, y0: float = 0.0) -> sg.Polygon:
    """A ``w`` m wide rectangle whose roundness against the TRUE circle is 0.2500: against
    PostGIS's circle (a hair larger) 0.24998, so legacy calls it linear; against shapely's
    own (smaller) circle polygon 0.2516, so ghsci's model does not."""
    lo, hi = 1.0, w
    for _ in range(200):
        h = (lo + hi) / 2
        r = (w * h) / (math.pi * (w * w + h * h) / 4)
        lo, hi = (h, hi) if r < 0.25 else (lo, h)
    return sg.box(x0, y0, x0 + w, y0 + h)


# ---------------------------------------------------------------------------
# Numerics
# ---------------------------------------------------------------------------


def test_the_legacy_bounding_circle_is_postgis_192_sided_polygon() -> None:
    square = sg.box(0, 0, 100, 100)
    radius = shapely.minimum_bounding_radius(square)
    circle = math.pi * radius**2
    assert om._mbc_area(square, legacy=True) == pytest.approx(  # noqa: SLF001
        circle * (192 * math.tan(math.pi / 192) / math.pi)
    )
    assert om._mbc_area(square, legacy=True) > circle  # noqa: SLF001
    assert om._roundness(square, legacy=True) == pytest.approx(  # noqa: SLF001
        square.area / (circle * (192 * math.tan(math.pi / 192) / math.pi))
    )
    # the diameter comes from the polygon's area: 2 sqrt(A / pi), a hair over the circle's
    assert om._diameter_m(square, legacy=True) == pytest.approx(  # noqa: SLF001
        2 * radius * math.sqrt(192 * math.tan(math.pi / 192) / math.pi)
    )
    assert om._diameter_m(square, legacy=True) > 2 * radius  # noqa: SLF001


def test_a_polygon_a_hair_under_the_roundness_limit_is_linear_only_under_the_legacy_circle() -> (
    None
):
    """See :func:`_hair_rect`."""
    rect = _hair_rect(400.0)
    assert om._area_ha(rect) > 0.5  # noqa: SLF001
    assert om._roundness(rect) > 0.25  # noqa: SLF001
    assert om._roundness(rect, legacy=True) < 0.25  # noqa: SLF001
    row = ("way", "1", dict(PARK), rect)
    assert _flags([row], legacy=True)[0].linear_feature
    assert not _flags([row], legacy=False)[0].linear_feature


def test_the_diameter_flagged_is_the_one_from_the_legacy_circle() -> None:
    square = sg.box(0, 0, 100, 100)
    row = ("way", "1", dict(PARK), square)
    own, legacy = _flags([row], legacy=False)[0], _flags([row], legacy=True)[0]
    assert own.diameter_m == pytest.approx(om._diameter_m(square))  # noqa: SLF001
    assert legacy.diameter_m == pytest.approx(om._diameter_m(square, legacy=True))  # noqa: SLF001
    assert legacy.diameter_m > own.diameter_m


# ---------------------------------------------------------------------------
# Rows: rings, tags, parts
# ---------------------------------------------------------------------------


def test_a_multipolygon_is_one_row_per_outer_ring_under_the_legacy_model() -> None:
    two_rings = sg.MultiPolygon([sg.box(0, 0, 100, 100), sg.box(500, 0, 600, 100)])
    rows = [
        ("relation", "7", dict(PARK), two_rings),
        ("way", "8", dict(PARK), sg.box(1000, 0, 1100, 100)),
    ]
    own = _flags(rows, legacy=False)
    legacy = _flags(rows, legacy=True)
    assert [(s.element_id, s.part) for s in own] == [("7", None), ("8", None)]
    assert [(s.element_id, s.part) for s in legacy] == [("7", 0), ("7", 1), ("8", None)]
    assert [s.geom.geom_type for s in legacy] == ["Polygon"] * 3


def test_a_tag_osm2pgsql_leaves_empty_is_never_seen() -> None:
    """``golf IS NULL`` is part of what makes a space public: legacy's ``golf`` column
    is never filled, so a park tagged golf=* is still public."""
    rows = [
        (
            "way",
            "1",
            {"leisure": "park", "golf": "driving_range"},
            sg.box(0, 0, 100, 100),
        )
    ]
    assert not _flags(rows, legacy=False)[0].public_access
    assert _flags(rows, legacy=True)[0].public_access


# ---------------------------------------------------------------------------
# Ring order: where a 20 m series of entry points starts
# ---------------------------------------------------------------------------


def test_osm2pgsql_writes_a_ring_counter_clockwise_from_its_westernmost_vertex() -> (
    None
):
    clockwise = sg.Polygon([(1, 1), (1, 0), (0, 0), (0, 1)])  # starts at the north-east
    ordered = om._osm2pgsql_ring_order(clockwise)  # noqa: SLF001
    assert list(ordered.exterior.coords) == [(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)]
    assert ordered.exterior.is_ccw
    # already counter-clockwise, starting elsewhere: only rotated
    ccw = sg.Polygon([(1, 0), (1, 1), (0, 1), (0, 0)])
    assert list(om._osm2pgsql_ring_order(ccw).exterior.coords)[0] == (0, 0)  # noqa: SLF001
    # the westernmost vertex ties on longitude: the southernmost of them
    assert list(
        om._osm2pgsql_ring_order(
            sg.Polygon([(0, 1), (1, 1), (1, 0), (0, 0)])
        ).exterior.coords
    )[0] == (0, 0)  # noqa: SLF001


def test_ring_order_leaves_the_holes_the_parts_and_the_vertices_alone() -> None:
    hole = [(0.2, 0.2), (0.2, 0.4), (0.4, 0.4), (0.4, 0.2)]
    shell = [(1, 1), (1, 0), (0, 0), (0, 1)]
    ordered = om._osm2pgsql_ring_order(sg.Polygon(shell, [hole]))  # noqa: SLF001
    assert [list(r.coords) for r in ordered.interiors] == [[*hole, hole[0]]]
    assert set(ordered.exterior.coords) == set(shell)
    two = sg.MultiPolygon(
        [sg.Polygon(shell), sg.Polygon([(5, 5), (5, 4), (4, 4), (4, 5)])]
    )
    parts = om._osm2pgsql_ring_order(two).geoms  # noqa: SLF001
    assert [list(p.exterior.coords)[0] for p in parts] == [(0, 0), (4, 4)]
    again = om._osm2pgsql_ring_order(om._osm2pgsql_ring_order(two))  # noqa: SLF001
    assert again.equals_exact(om._osm2pgsql_ring_order(two), 0)  # noqa: SLF001


def test_a_row_the_mask_does_not_touch_keeps_its_ring_under_the_legacy_model() -> None:
    """Legacy rewrites a row with ``ST_Difference`` only where it ``ST_Intersects`` the
    mask. A park inside the bounding box of an L-shaped mask, clear of the L, is
    not touched; an overlay would reorder its ring (and so its entry points)."""
    mask = (
        "way",
        "9",
        {"landuse": "industrial"},
        sg.Polygon([(0, 0), (100, 0), (100, 10), (10, 10), (10, 100), (0, 100)]),
    )
    park = ("way", "1", dict(PARK), sg.box(40, 40, 90, 90))
    loader = om.OpenSpaceLoader()
    kept = loader._build_open_spaces([park, mask], D, legacy=True)  # noqa: SLF001
    assert list(kept[0].geom.exterior.coords) == list(park[3].exterior.coords)
    rewritten = loader._build_open_spaces([park, mask], D, legacy=False)  # noqa: SLF001
    assert list(rewritten[0].geom.exterior.coords) != list(park[3].exterior.coords)
    # ...while one the mask does cut is cut
    cut = ("way", "2", dict(PARK), sg.box(5, 5, 50, 50))
    both = loader._build_open_spaces([cut, mask], D, legacy=True)  # noqa: SLF001
    assert (
        both[0].geom.area
        == pytest.approx(50 * 50 - 5 * 5 * 0 - (45 * 5 + 5 * 40 + 0), rel=1e-9)
        or both[0].geom.area < cut[3].area
    )


# ---------------------------------------------------------------------------
# Clusters
# ---------------------------------------------------------------------------


def test_polygons_within_a_millimetre_cluster_under_the_legacy_model_only() -> None:
    a, b = sg.box(0, 0, 100, 100), sg.box(100.0005, 0, 200, 100)  # 0.5 mm apart
    assert len(om._connected_components([a, b])) == 2  # noqa: SLF001
    assert len(om._connected_components([a, b], within=0.001)) == 1  # noqa: SLF001
    rows = [("way", "1", dict(PARK), a), ("way", "2", dict(PARK), b)]
    assert len(om._cluster_public_aos(_flags(rows, legacy=False), D)) == 2  # noqa: SLF001
    assert len(om._cluster_public_aos(_flags(rows, legacy=True), D, legacy=True)) == 1  # noqa: SLF001
    apart = [rows[0], ("way", "3", dict(PARK), sg.box(100.002, 0, 200, 100))]  # 2 mm
    assert len(om._cluster_public_aos(_flags(apart, legacy=True), D, legacy=True)) == 2  # noqa: SLF001


def test_a_polygon_the_mask_cut_in_parts_bridges_its_neighbours_but_is_lost_from_the_area() -> (
    None
):
    """Park A (1.2 ha) between B and C (1 ha each) is cut in two by an industrial strip.
    Legacy: the three cluster (A's row touches both), but A has no single-piece
    geometry to re-join, so the area is B and C alone, 2 ha. ghsci's own model keeps
    both pieces of A: 3 ha."""
    rows = [
        ("way", "1", dict(PARK), sg.box(0, 0, 120, 100)),  # A, cut by the strip
        ("way", "2", dict(PARK), sg.box(-100, 0, 0, 100)),  # B, touches A at x = 0
        ("way", "3", dict(PARK), sg.box(120, 0, 220, 100)),  # C, touches A at x = 120
        ("way", "4", {"landuse": "industrial"}, sg.box(50, -10, 70, 110)),  # the mask
    ]
    own = om._cluster_public_aos(_flags(rows, legacy=False), D)  # noqa: SLF001
    legacy_spaces = _flags(rows, legacy=True)
    legacy = om._cluster_public_aos(legacy_spaces, D, legacy=True)  # noqa: SLF001
    assert [round(a.public_area_ha, 4) for a in own] == [3.0]
    assert [round(a.public_area_ha, 4) for a in legacy] == [2.0]
    cut = next(s for s in legacy_spaces if s.element_id == "1")
    assert cut.multi_part
    assert not om._in_legacy_aos(cut)  # noqa: SLF001


def test_a_polygon_the_mask_cut_in_parts_is_lost_even_with_no_neighbour() -> None:
    rows = [
        ("way", "1", dict(PARK), sg.box(0, 0, 220, 100)),  # 2.2 ha, cut by the strip
        ("way", "4", {"landuse": "industrial"}, sg.box(50, -10, 70, 110)),
    ]
    own = om._cluster_public_aos(_flags(rows, legacy=False), D)  # noqa: SLF001
    legacy = om._cluster_public_aos(_flags(rows, legacy=True), D, legacy=True)  # noqa: SLF001
    assert [round(a.public_area_ha, 4) for a in own] == [2.0]
    assert legacy == []


def test_a_linear_polygon_the_mask_cut_in_parts_is_lost_too() -> None:
    """Legacy's branch 3 (a public linear feature, on its own) re-joins on geometry as well."""
    long_park = _hair_rect(400.0)
    rows = [
        ("way", "1", dict(PARK), long_park),
        ("way", "4", {"landuse": "industrial"}, sg.box(150, -10, 170, 200)),
    ]
    own = _flags(rows, legacy=False)
    assert own[0].linear_feature and not own[0].acceptable_linear
    assert len(om._cluster_public_aos(own, D)) == 1  # noqa: SLF001
    legacy = _flags(rows, legacy=True)
    assert legacy[0].linear_feature and legacy[0].multi_part
    assert om._cluster_public_aos(legacy, D, legacy=True) == []  # noqa: SLF001


def test_the_rings_of_one_element_are_told_apart_by_their_number_when_naming_the_area() -> (
    None
):
    """Two touching rings of relation 7 form one area; its name does not depend on the
    order the rings come in."""
    rows = [
        ("relation", "7", dict(PARK), sg.box(0, 0, 100, 100)),
        ("relation", "7", dict(PARK), sg.box(100, 0, 200, 100)),
    ]
    spaces = _flags(rows, legacy=True)
    assert [s.part for s in spaces] == [None, None]  # one polygon each: not multi-ring
    ring0, ring1 = (
        om._OS(  # noqa: SLF001
            element_type="relation",
            element_id="7",
            tags=dict(PARK),
            geom=sg.box(i * 100, 0, i * 100 + 100, 100),
            idx=i,
            part=i,
        )
        for i in (0, 1)
    )
    assert om._pick_rep([ring1, ring0]).part == 0  # noqa: SLF001
    assert om._pick_rep([ring0, ring1]).part == 0  # noqa: SLF001


# ---------------------------------------------------------------------------
# The loader
# ---------------------------------------------------------------------------


def _upstreams(tmp_path: Path, rows: list[tuple[str, dict[str, str], Any]]) -> Any:
    parquet = tmp_path / "osm.parquet"
    _write_osm(parquet, [(fid, tags, _lonlat_box(*g.bounds)) for fid, tags, g in rows])
    return parquet


def _derive_rows(
    tmp_path: Path, rows: list[tuple[str, dict[str, str], Any]], **params: Any
) -> list[str]:
    """References of the areas ``derive`` makes from boxes given in EPSG:3857 metres."""
    return sorted(
        f.source_record_ref for f in _derive_features(tmp_path, rows, **params)
    )


def _derive_features(
    tmp_path: Path, rows: list[tuple[str, dict[str, str], Any]], **params: Any
) -> list[Any]:
    parquet = _upstreams(tmp_path, rows)
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=om.OpenSpaceLoaderParams(
            feature_type_id=str(uuid4()), metric_crs="EPSG:3857", **params
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = om.OpenSpaceLoader().derive(
        ctx,
        {
            "region": _make_region_upstream_box(sg.box(-0.01, -0.01, 0.01, 0.01)),
            "osm": _osm_upstream(parquet),
        },
    )
    return list(batch.features)


def _derive(tmp_path: Path, **params: Any) -> list[str]:
    parquet = tmp_path / "osm.parquet"
    two_rings = sg.MultiPolygon([sg.box(0, 0, 100, 100), sg.box(500, 0, 600, 100)])
    from shapely.geometry import MultiPolygon

    _write_osm(
        parquet,
        [
            (
                "relation/9",
                {"leisure": "park", "type": "multipolygon"},
                MultiPolygon([_lonlat_box(*r.bounds) for r in two_rings.geoms]),
            )
        ],
    )
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=om.OpenSpaceLoaderParams(
            feature_type_id=str(uuid4()), metric_crs="EPSG:3857", **params
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = om.OpenSpaceLoader().derive(
        ctx,
        {
            "region": _make_region_upstream_box(sg.box(-0.01, -0.01, 0.01, 0.01)),
            "osm": _osm_upstream(parquet),
        },
    )
    return sorted(f.source_record_ref for f in batch.features)


def test_the_legacy_model_names_each_ring_s_area_apart(tmp_path: Path) -> None:
    assert _derive(tmp_path) == ["open_space_relation_9"]
    (tmp_path / "legacy").mkdir()
    assert _derive(tmp_path / "legacy", osm_model="legacy") == [
        "open_space_relation_9_part0",
        "open_space_relation_9_part1",
    ]


def test_the_unset_model_leaves_the_loader_parameters_as_they_were() -> None:
    plain = om.OpenSpaceLoaderParams(feature_type_id=str(uuid4()))
    assert "osm_model" not in plain.model_dump()
    ruled = om.OpenSpaceLoaderParams(feature_type_id=str(uuid4()), osm_model="legacy")
    assert ruled.model_dump(mode="json")["osm_model"] == "legacy"
    assert (
        om.OpenSpaceLoaderParams.model_validate(ruled.model_dump(mode="json")) == ruled
    )


def test_derive_stores_a_lone_area_with_the_ring_osm2pgsql_wrote(
    tmp_path: Path,
) -> None:
    """The ring a feature is stored with decides where its entry points start: under the
    legacy model counter-clockwise from the westernmost vertex, as osm2pgsql wrote it and
    legacy's ``ST_Union`` of one polygon returns it. ghsci's own model keeps the OSM way's
    order."""
    rows = [("way/1", dict(PARK), sg.box(0, 0, 100, 100))]

    def ring(name: str, **params: Any) -> Any:
        (tmp_path / name).mkdir()
        (feature,) = _derive_features(tmp_path / name, rows, **params)
        return shapely.from_wkb(bytes.fromhex(feature.geometry_wkb_hex)).exterior

    own, legacy = ring("own"), ring("legacy", osm_model="legacy")
    lons, lats = zip(*legacy.coords, strict=True)
    assert legacy.is_ccw
    assert (legacy.coords[0][0], legacy.coords[0][1]) == (min(lons), min(lats))
    assert own.coords[0] != legacy.coords[0]


def test_derive_clusters_polygons_within_a_millimetre_under_the_legacy_model(
    tmp_path: Path,
) -> None:
    rows = [
        ("way/1", dict(PARK), sg.box(0, 0, 100, 100)),
        ("way/2", dict(PARK), sg.box(100.0005, 0, 200, 100)),  # 0.5 mm away
    ]
    assert _derive_rows(tmp_path, rows) == ["open_space_way_1", "open_space_way_2"]
    (tmp_path / "legacy").mkdir()
    assert _derive_rows(tmp_path / "legacy", rows, osm_model="legacy") == [
        "open_space_way_1"
    ]


def test_derive_flags_a_polygon_a_hair_under_the_roundness_limit_as_linear_under_the_legacy_model(
    tmp_path: Path,
) -> None:
    """A linear feature no larger space contains leaves its neighbour's area and stands
    alone (legacy's branch 3); under ghsci's model it is round enough to stay in it."""
    rows = [
        ("way/1", dict(PARK), _hair_rect(400.0)),
        # a square park touching it along under 50 m: not enough to re-admit it
        ("way/2", dict(PARK), sg.box(-150, 50, 0, 200)),
    ]
    assert _derive_rows(tmp_path, rows) == ["open_space_way_1"]
    (tmp_path / "legacy").mkdir()
    assert _derive_rows(tmp_path / "legacy", rows, osm_model="legacy") == [
        "open_space_way_1",
        "open_space_way_2",
    ]


def _surface(tmp_path: Path, rows: list[tuple[str, dict[str, str], Any]]) -> list[Any]:
    return om.all_areas_of_open_space(
        _upstreams(tmp_path, rows), sg.box(-0.01, -0.01, 0.01, 0.01), "EPSG:3857"
    )


def test_the_surface_origins_are_kept_out_of_is_made_the_legacy_way(
    tmp_path: Path,
) -> None:
    """The exclusion surface is legacy's whatever the loader's model is: a polygon the
    mask cut in parts is not in it."""
    from shapely.ops import unary_union

    cut = ("way/1", dict(PARK), sg.box(0, 0, 220, 100))
    mask = ("way/2", {"landuse": "industrial"}, sg.box(50, -10, 70, 110))
    kept = ("way/3", dict(PARK), sg.box(1000, 0, 1100, 100))
    surface = unary_union(_surface(tmp_path, [cut, mask, kept]))
    assert surface.area == pytest.approx(100 * 100, rel=1e-6)
    assert surface.contains(sg.Point(1050, 50))
    assert not surface.intersects(sg.Point(10, 50))


def test_the_surface_origins_are_kept_out_of_has_legacy_s_flags(tmp_path: Path) -> None:
    """A non-public polygon inside a public one is in the surface, unless it is a
    linear feature nothing re-admits: here both are linear (hair under the roundness limit,
    against PostGIS's circle only), so the inner one is in no branch. Against shapely's own
    circle neither is linear, and the inner one is."""
    outer = _hair_rect(1400.0)
    inner = _hair_rect(1000.0, 100.0, 40.0)
    assert outer.contains(inner)
    rows = [
        ("way/1", dict(PARK), outer),
        ("way/2", {"leisure": "park", "amenity": "bank"}, inner),  # not public
    ]
    assert len(_surface(tmp_path, rows)) == 1
    flags = [("way", "1", dict(PARK), outer), ("way", "2", rows[1][1], inner)]
    legacy, own = _flags(flags, legacy=True), _flags(flags, legacy=False)
    assert not legacy[1].public_access and legacy[1].within_public
    assert legacy[1].linear_feature and not legacy[1].acceptable_linear
    assert not om._in_legacy_aos(legacy[1])  # noqa: SLF001
    assert om._in_legacy_aos(own[1])  # noqa: SLF001


# ---------------------------------------------------------------------------
# Large open space
# ---------------------------------------------------------------------------


def test_large_means_more_than_one_and_a_half_hectares_under_the_legacy_methodology() -> (
    None
):
    from ghsci.indicators.builtins.accessibility import _matches_predicate
    from ghsci.indicators.builtins.destinations import Access, Destination

    spec = Destination(
        key="x",
        type_slug="open_space",
        predicate_kind="area_ha_ge",
        criterion="1.5",
        access=Access(phrase="x", label="x", summary="x"),
    )

    def feat(area: float) -> Any:
        return type("F", (), {"attributes_json": {"area_ha": area}})()

    own, legacy = resolve_methodology("legacy_v0"), resolve_methodology("legacy_v4_16")
    assert _matches_predicate(feat(1.5), spec, own)
    assert not _matches_predicate(feat(1.5), spec, legacy)
    assert _matches_predicate(feat(1.5000001), spec, legacy)
    assert not _matches_predicate(feat(1.4999), spec, legacy)
