"""Tier 2 — PoiLoader pure-Python categorization core.

Covers the categorization + conflation + attribute-build logic without
DuckDB or QuackOSM. The runner-level + DuckDB-spatial-read paths
are exercised in ``tests/contract/test_poi_loader_contract.py``."""

from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace

import pytest
import shapely.geometry as sg
import shapely.wkb
import yaml

from ghsci.loaders.builtins._poi_conflation import (
    _candidate_pairs,
    _haversine_m,
    conflate,
    normalize_name,
)
from ghsci.loaders.builtins.poi import (
    OsmRecord,
    _build_attributes,
    _categories_sql,
    _CategorySpec,
    _classify,
    _collect_rule_keys,
    _DestinationsConfig,
    _load_destinations,
    _pt_category_ids,
)
from ghsci.loaders.taxonomies.match_expression import (
    And,
    Not,
    Or,
    TagEq,
    TagIn,
    TagMatches,
    TagNotIn,
    TagNotPresent,
    TagPresent,
)

PACKAGED_YAML = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "ghsci"
    / "loaders"
    / "data"
    / "who_destinations.yaml"
)


@pytest.mark.unit
def test_packaged_who_destinations_yaml_loads_cleanly() -> None:
    cats = _load_destinations(
        base_path=PACKAGED_YAML,
        overlay_path=None,
        preset_registry=None,
    )
    ids = {c.id for c in cats}
    # All 9 legacy categories present (sourced from
    # osm_destination_definitions.csv).
    assert ids == {
        "fresh_food_market",
        "convenience",
        "pt_any",
        "restaurant",
        "cafe",
        "food_court",
        "fast_food",
        "pub",
        "bar",
    }


@pytest.mark.unit
def test_layer2_overlay_replaces_base_category_by_id(tmp_path: Path) -> None:
    """Operator overlay with the same category id REPLACES the base
    entry — mirrors OpenPOIService overlay semantics."""
    overlay = {
        "schema_version": "1.0",
        "categories": [
            {
                "id": "cafe",
                "label": "Cafe (operator override)",
                "rule": {"type": "tag_eq", "key": "amenity", "value": "biergarten"},
                "dedup_distance_m": 50.0,
                "prefer": "polygon",
            }
        ],
    }
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(yaml.safe_dump(overlay))

    cats = _load_destinations(
        base_path=PACKAGED_YAML,
        overlay_path=overlay_path,
        preset_registry=None,
    )
    cafe = next(c for c in cats if c.id == "cafe")
    assert cafe.label == "Cafe (operator override)"
    assert cafe.dedup_distance_m == 50.0
    assert cafe.prefer == "polygon"


@pytest.mark.unit
def test_layer2_overlay_can_add_new_category(tmp_path: Path) -> None:
    overlay = {
        "schema_version": "1.0",
        "categories": [
            {
                "id": "library",
                "label": "Library",
                "rule": {"type": "tag_eq", "key": "amenity", "value": "library"},
            }
        ],
    }
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(yaml.safe_dump(overlay))
    cats = _load_destinations(
        base_path=PACKAGED_YAML,
        overlay_path=overlay_path,
        preset_registry=None,
    )
    assert any(c.id == "library" for c in cats)


@pytest.mark.unit
def test_match_expression_idl_validates_recursive_grammar() -> None:
    expr = And(
        clauses=[
            Or(
                clauses=[
                    TagEq(key="amenity", value="cafe"),
                    TagIn(key="shop", values=["bakery", "pastry"]),
                ]
            ),
            Not(clause=TagPresent(key="disused")),
        ]
    )
    assert expr.matches({"amenity": "cafe"}) is True
    assert expr.matches({"shop": "bakery"}) is True
    assert expr.matches({"amenity": "cafe", "disused": "yes"}) is False
    assert expr.matches({"highway": "residential"}) is False


@pytest.mark.unit
def test_classifier_emits_one_pair_per_matching_category() -> None:
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    # An OSM object that legitimately falls under multiple categories
    # gets a row per category (e.g. a marketplace is BOTH
    # fresh_food_market and could conceivably be tagged convenience
    # in some cities — separate categories, separate POIs).
    rec = OsmRecord(
        element_type="node",
        element_id="1",
        tags={"amenity": "marketplace"},
        geometry_wkb_hex="00",
        centroid_lon=12.5,
        centroid_lat=45.0,
    )
    matches = _classify([rec], cats)
    matched_ids = {c.id for c, _ in matches}
    assert "fresh_food_market" in matched_ids


# ---------------------------------------------------------------------
# Evidence-based conflation (see _poi_conflation.py). One test per rule
# plus one per measured attack case from the Las Palmas investigation.
# ---------------------------------------------------------------------


def _cats() -> list[_CategorySpec]:
    return _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )


def _cat(cat_id: str) -> _CategorySpec:
    return next(c for c in _cats() if c.id == cat_id)


def _node(eid: str, lon: float, lat: float, tags: dict[str, str]) -> OsmRecord:
    point = sg.Point(lon, lat)
    return OsmRecord(
        element_type="node",
        element_id=eid,
        tags=tags,
        geometry_wkb_hex=shapely.wkb.dumps(point).hex().upper(),
        centroid_lon=lon,
        centroid_lat=lat,
        raw_geometry_wkb_hex=shapely.wkb.dumps(point).hex().upper(),
    )


def _way(
    eid: str, lon: float, lat: float, tags: dict[str, str], half_deg: float = 0.0002
) -> OsmRecord:
    poly = sg.box(lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)
    centroid = poly.centroid
    return OsmRecord(
        element_type="way",
        element_id=eid,
        tags=tags,
        geometry_wkb_hex=shapely.wkb.dumps(centroid).hex().upper(),
        centroid_lon=centroid.x,
        centroid_lat=centroid.y,
        raw_geometry_wkb_hex=shapely.wkb.dumps(poly).hex().upper(),
    )


@pytest.mark.unit
def test_conflation_merges_unnamed_node_inside_named_polygon() -> None:
    """R1 classic twin: an unnamed supermarket node inside the named
    supermarket building polygon is ONE venue; prefer=polygon keeps the
    way and records audit provenance."""
    fresh_food = _cat("fresh_food_market")
    way = _way("200", 12.5, 45.0, {"shop": "supermarket", "name": "Spar"})
    node = _node("100", 12.5, 45.0, {"shop": "supermarket"})

    result = conflate([(fresh_food, node), (fresh_food, way)])

    assert len(result.kept) == 1
    kept = result.kept[0][1]
    assert kept.element_type == "way"
    merges = result.merged[("way", "200")]
    assert [(m.element_type, m.element_id) for m in merges] == [("node", "100")]
    assert merges[0].rule_id == "containment_twin"


@pytest.mark.unit
def test_conflation_keeps_named_different_node_inside_polygon() -> None:
    """Measured attack case ('Dino Shop' node inside 'BP Guanarteme'
    fuel-station polygon): containment WITHOUT name compatibility is two
    venues — both kept."""
    convenience = _cat("convenience")
    way = _way("525687907", 12.5, 45.0, {"amenity": "fuel", "name": "BP Guanarteme"})
    node = _node("5448796505", 12.5, 45.0, {"shop": "convenience", "name": "Dino Shop"})

    result = conflate([(convenience, node), (convenience, way)])

    assert len(result.kept) == 2
    assert result.merged == {}


@pytest.mark.unit
def test_conflation_keeps_brand_and_brand_express_apart() -> None:
    """'Spar' vs 'Spar Express' 4 m apart are distinct franchise formats —
    substring is NOT identity, both kept."""
    fresh_food = _cat("fresh_food_market")
    a = _node("1", 12.5000, 45.0, {"shop": "supermarket", "name": "Spar"})
    b = _node("2", 12.50005, 45.0, {"shop": "supermarket", "name": "Spar Express"})

    result = conflate([(fresh_food, a), (fresh_food, b)])

    assert len(result.kept) == 2


@pytest.mark.unit
def test_conflation_flags_exact_name_without_second_signal() -> None:
    """Two 'Relay' kiosks 10 m apart in a station: exact name alone is
    brand identity, not venue identity — both kept, flagged
    possible_duplicate for review (OSM conflation doctrine)."""
    convenience = _cat("convenience")
    a = _node("1", 12.5000, 45.0, {"shop": "kiosk", "name": "Relay"})
    b = _node("2", 12.500127, 45.0, {"shop": "kiosk", "name": "Relay"})

    result = conflate([(convenience, a), (convenience, b)])

    assert len(result.kept) == 2
    assert ("node", "1") in result.possible_duplicates


@pytest.mark.unit
def test_conflation_merges_exact_name_with_identity_signal() -> None:
    """R2: exact name PLUS a shared strong identifier (wikidata) IS venue
    identity — merged."""
    fresh_food = _cat("fresh_food_market")
    a = _node(
        "1",
        12.5000,
        45.0,
        {"shop": "supermarket", "name": "Mercado Central", "wikidata": "Q42"},
    )
    b = _node(
        "2",
        12.50005,
        45.0,
        {"shop": "supermarket", "name": "Mercado Central", "wikidata": "Q42"},
    )

    result = conflate([(fresh_food, a), (fresh_food, b)])

    assert len(result.kept) == 1
    assert result.merged[("node", "1")][0].rule_id == "name_identity_twin"


@pytest.mark.unit
def test_conflation_merges_ptv2_platform_stop_position_pair() -> None:
    """R3: platform + stop_position ≤10 m = ONE stop per the PTv2 schema;
    prefer=node keeps the node."""
    pt_any = _cat("pt_any")
    platform = _node("1", 12.5, 45.0, {"public_transport": "platform", "bus": "yes"})
    stop_pos = _node(
        "2", 12.50008, 45.0, {"public_transport": "stop_position", "bus": "yes"}
    )

    result = conflate(
        [(pt_any, platform), (pt_any, stop_pos)],
        pt_category_ids=frozenset({"pt_any"}),
    )

    assert len(result.kept) == 1
    (key,) = result.merged
    assert result.merged[key][0].rule_id == "pt_pair_10m"


@pytest.mark.unit
def test_conflation_keeps_same_kind_pt_pair() -> None:
    """Two platforms 20 m apart = opposite-direction stops — NEVER merged
    (the measured 72/105 false-deletion class)."""
    pt_any = _cat("pt_any")
    a = _node("1", 12.5000, 45.0, {"highway": "bus_stop"})
    b = _node("2", 12.500254, 45.0, {"highway": "bus_stop"})

    result = conflate([(pt_any, a), (pt_any, b)], pt_category_ids=frozenset({"pt_any"}))

    assert len(result.kept) == 2
    assert result.merged == {}


@pytest.mark.unit
def test_conflation_station_never_absorbs_platform() -> None:
    pt_any = _cat("pt_any")
    station = _way("10", 12.5, 45.0, {"public_transport": "station"})
    platform = _node("1", 12.5, 45.0, {"public_transport": "platform"})

    result = conflate(
        [(pt_any, station), (pt_any, platform)],
        pt_category_ids=frozenset({"pt_any"}),
    )

    assert len(result.kept) == 2


@pytest.mark.unit
def test_conflation_keeps_distant_pois() -> None:
    """Two cafes 500 m apart stay separate (baseline sanity)."""
    cafe = _cat("cafe")
    a = _node("1", 12.5000, 45.0, {"amenity": "cafe", "name": "A"})
    b = _node("2", 12.5060, 45.0, {"amenity": "cafe", "name": "A"})

    result = conflate([(cafe, a), (cafe, b)])

    assert len(result.kept) == 2


@pytest.mark.unit
def test_conflation_is_deterministic_under_input_shuffle() -> None:
    """Input order can never change survivors or provenance."""
    fresh_food = _cat("fresh_food_market")
    records = [
        _way("200", 12.5, 45.0, {"shop": "supermarket", "name": "Spar"}),
        _node("100", 12.5, 45.0, {"shop": "supermarket"}),
        _node("300", 12.501, 45.0, {"shop": "bakery", "name": "Europan"}),
        _node("400", 12.50101, 45.0, {"shop": "bakery", "name": "Udaco"}),
    ]
    baseline = None
    for seed in range(6):
        shuffled = records[:]
        random.Random(seed).shuffle(shuffled)
        result = conflate([(fresh_food, r) for r in shuffled])
        signature = (
            sorted((r.element_type, r.element_id) for _, r in result.kept),
            {
                k: [(m.element_type, m.element_id, m.rule_id) for m in v]
                for k, v in result.merged.items()
            },
        )
        if baseline is None:
            baseline = signature
        assert signature == baseline


@pytest.mark.unit
def test_pt_category_detection_via_rule_keys() -> None:
    cats = _cats()
    pt_ids = _pt_category_ids(cats)
    assert "pt_any" in pt_ids
    assert "fresh_food_market" not in pt_ids
    assert "convenience" not in pt_ids


@pytest.mark.unit
def test_normalize_name_strips_accents_and_case() -> None:
    assert normalize_name("  Frutería  ROBERTO ") == "fruteria roberto"
    assert normalize_name(None) == ""


@pytest.mark.unit
def test_attributes_capture_quality_flags_and_multilang_names() -> None:
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    cafe = next(c for c in cats if c.id == "cafe")
    rec = OsmRecord(
        element_type="node",
        element_id="42",
        tags={
            "amenity": "cafe",
            "name": "Bar Centrale",
            "name:it": "Bar Centrale",
            "name:en": "Central Bar",
            "addr:street": "Via Roma",
            "addr:housenumber": "12",
        },
        geometry_wkb_hex="aa",
        centroid_lon=12.5,
        centroid_lat=45.0,
    )
    name, attrs = _build_attributes(rec, cafe)
    assert name == "Bar Centrale"
    assert attrs["category_id"] == "cafe"
    assert attrs["name_languages"] == {"it": "Bar Centrale", "en": "Central Bar"}
    assert attrs["addr"] == {"street": "Via Roma", "housenumber": "12"}
    flags = attrs["quality_flags"]
    assert flags["has_name"] is True
    assert flags["has_address"] is True
    assert flags["source_element_type"] == "node"
    assert flags["name_language_count"] == 2


@pytest.mark.unit
def test_attributes_quality_flags_missing_name_and_address() -> None:
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    pub = next(c for c in cats if c.id == "pub")
    rec = OsmRecord(
        element_type="way",
        element_id="7",
        tags={"amenity": "pub"},
        geometry_wkb_hex="cc",
        centroid_lon=12.5,
        centroid_lat=45.0,
    )
    name, attrs = _build_attributes(rec, pub)
    assert name is None
    flags = attrs["quality_flags"]
    assert flags["has_name"] is False
    assert flags["has_address"] is False
    assert flags["source_element_type"] == "way"
    assert flags["name_language_count"] == 0


@pytest.mark.unit
def test_collect_rule_keys_deduplicates_and_walks_recursive_grammar() -> None:
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    keys = _collect_rule_keys(cats)
    # Each of these keys appears in at least one rule across the 9
    # categories; the SQL pre-filter relies on the union being
    # populated with everything.
    for key in (
        "shop",
        "amenity",
        "highway",
        "railway",
        "public_transport",
        "building",
        "name",
    ):
        assert key in keys, f"missing key {key!r}"


@pytest.mark.unit
def test_compiled_sql_has_exact_python_rule_semantics() -> None:
    """Pushdown may prune impossible rows, never a valid taxonomy match."""
    from ghsci.storage.duckdb.spatial_session import spatial_session

    rows = [
        {"shop": "supermarket", "name": "Market One"},
        {"amenity": "cafe", "name": "Cafe Two"},
        {"building": "yes"},
        {"irrelevant": "value"},
    ]
    expressions = [
        TagEq(key="shop", value="supermarket"),
        TagIn(key="amenity", values=["cafe", "restaurant"]),
        TagPresent(key="name"),
        TagNotIn(key="building", values=["yes", "retail"]),
        TagNotPresent(key="shop"),
        TagMatches(key="name", pattern=r"Cafe .*"),
        Not(clause=TagMatches(key="name", pattern=r"Cafe .*")),
        And(
            clauses=[
                TagPresent(key="name"),
                Not(clause=TagEq(key="amenity", value="cafe")),
            ]
        ),
        Or(
            clauses=[
                TagEq(key="shop", value="supermarket"),
                TagEq(key="amenity", value="cafe"),
            ]
        ),
        # Missing keys are False for TagEq, therefore True under Python ``not``.
        Not(clause=TagEq(key="shop", value="supermarket")),
    ]
    with spatial_session() as con:
        con.execute(
            "CREATE TEMP TABLE tag_rows AS SELECT * FROM (VALUES "
            "(0, MAP {'shop': 'supermarket', 'name': 'Market One'}),"
            "(1, MAP {'amenity': 'cafe', 'name': 'Cafe Two'}),"
            "(2, MAP {'building': 'yes'}),"
            "(3, MAP {'irrelevant': 'value'})"
            ") AS t(id, tags)"
        )
        for expression in expressions:
            category = _CategorySpec(id="test", label="Test", rule=expression)
            sql, binds = _categories_sql([category])
            actual = {
                row[0]
                for row in con.execute(
                    f"SELECT id FROM tag_rows WHERE {sql} ORDER BY id", binds
                ).fetchall()
            }
            expected = {i for i, tags in enumerate(rows) if expression.matches(tags)}
            assert expected <= actual, expression

            def has_regex(node: object) -> bool:
                if isinstance(node, TagMatches):
                    return True
                if hasattr(node, "clauses"):
                    return any(has_regex(child) for child in node.clauses)
                if hasattr(node, "clause"):
                    return has_regex(node.clause)
                return False

            if not has_regex(expression):
                assert actual == expected, expression


@pytest.mark.unit
def test_spherical_candidate_index_handles_antimeridian() -> None:
    records = [
        (None, SimpleNamespace(centroid_lon=179.9, centroid_lat=0.0)),
        (None, SimpleNamespace(centroid_lon=-179.9, centroid_lat=0.0)),
        (None, SimpleNamespace(centroid_lon=0.0, centroid_lat=0.0)),
    ]
    assert _candidate_pairs(records, 25_000).tolist() == [[0, 1]]


@pytest.mark.unit
def test_conflation_does_not_compare_spatially_distant_pairs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The indexed path is candidate-bounded rather than quadratic."""
    import ghsci.loaders.builtins._poi_conflation as conflation_module

    category = _CategorySpec(
        id="cafe",
        label="Cafe",
        rule=TagEq(key="amenity", value="cafe"),
        dedup_distance_m=25.0,
    )
    records = [
        SimpleNamespace(
            element_type="node",
            element_id=str(i),
            tags={"amenity": "cafe", "name": f"Cafe {i}"},
            centroid_lon=i * 0.01,
            centroid_lat=0.0,
            raw_geometry_wkb_hex=None,
        )
        for i in range(1_000)
    ]
    calls = 0
    original = conflation_module._haversine_m

    def counted(*args: float) -> float:
        nonlocal calls
        calls += 1
        return original(*args)

    monkeypatch.setattr(conflation_module, "_haversine_m", counted)
    result = conflate([(category, record) for record in records])

    assert len(result.kept) == len(records)
    assert calls == 0


@pytest.mark.unit
def test_haversine_known_distance() -> None:
    # 1° of latitude ≈ 111.32 km. Sanity-check the haversine helper
    # against that.
    d = _haversine_m(0.0, 0.0, 0.0, 1.0)
    assert 111_000 < d < 112_000


@pytest.mark.unit
def test_destinations_config_rejects_invalid_prefer() -> None:
    bad = {
        "schema_version": "1.0",
        "categories": [
            {
                "id": "foo",
                "label": "Foo",
                "rule": {"type": "tag_eq", "key": "amenity", "value": "x"},
                "prefer": "bogus",
            }
        ],
    }
    with pytest.raises(ValueError):
        _DestinationsConfig.model_validate(bad)


@pytest.mark.unit
def test_category_spec_rejects_extra_fields() -> None:
    """Pydantic strict mode (`extra='forbid'`) catches typos at YAML
    parse time — operators get a loud error instead of a silent
    misconfig."""
    with pytest.raises(ValueError):
        _CategorySpec.model_validate(
            {
                "id": "x",
                "label": "X",
                "rule": {"type": "tag_eq", "key": "a", "value": "b"},
                "preferr": "polygon",  # typo
            }
        )


@pytest.mark.unit
def test_select_preset_without_registry_raises_clear_error(tmp_path: Path) -> None:
    """A category that uses ``select_preset`` but no PresetRegistry
    is wired in fails at load-time with a message pointing at the
    operator's misconfig (id_presets_dir not set)."""
    overlay = {
        "schema_version": "1.0",
        "categories": [
            {
                "id": "test_school",
                "label": "Test school",
                "rule": {"type": "select_preset", "preset_id": "amenity/school"},
            }
        ],
    }
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(yaml.safe_dump(overlay))
    with pytest.raises(ValueError, match="id_presets_dir"):
        _load_destinations(
            base_path=PACKAGED_YAML,
            overlay_path=overlay_path,
            preset_registry=None,
        )


# ---- F2: PoiLoader.source_fingerprint ------------------------------------


@pytest.mark.unit
def test_poi_source_fingerprint_tracks_operator_files(tmp_path: Path) -> None:
    from ghsci.loaders.builtins.poi import PoiLoader

    who = tmp_path / "who.yml"
    who.write_bytes(b"who v1")
    fp1 = PoiLoader.source_fingerprint({"who_destinations_path": str(who)})
    who.write_bytes(b"who v2 - revised destinations")
    fp2 = PoiLoader.source_fingerprint({"who_destinations_path": str(who)})
    assert fp1 != fp2
    # id_presets_dir files are hashed too.
    presets = tmp_path / "presets"
    presets.mkdir()
    (presets / "a.yml").write_bytes(b"preset a")
    fp3 = PoiLoader.source_fingerprint(
        {"who_destinations_path": str(who), "id_presets_dir": str(presets)}
    )
    assert fp3 != fp2


@pytest.mark.unit
def test_poi_source_fingerprint_stable_constant_without_paths() -> None:
    from ghsci.loaders.builtins.poi import PoiLoader

    fp = PoiLoader.source_fingerprint({})
    assert isinstance(fp, str) and fp
    assert fp == PoiLoader.source_fingerprint({"who_destinations_path": None})


@pytest.mark.unit
def test_poi_source_fingerprint_missing_file_raises(tmp_path: Path) -> None:
    from ghsci.loaders.builtins.poi import PoiLoader

    with pytest.raises(FileNotFoundError):
        PoiLoader.source_fingerprint(
            {"who_destinations_path": str(tmp_path / "absent.yml")}
        )
