"""Tier 2 — PoiLoader pure-Python categorization core.

Covers the categorization + dedup + attribute-build logic without
DuckDB or QuackOSM. The runner-level + DuckDB-spatial-read paths
are exercised in ``tests/contract/test_poi_loader_contract.py``."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ghsci.loaders.builtins.poi import (
    OsmRecord,
    _build_attributes,
    _CategorySpec,
    _classify,
    _collect_rule_keys,
    _dedup_within_category,
    _DestinationsConfig,
    _haversine_m,
    _load_destinations,
)
from ghsci.loaders.taxonomies.match_expression import (
    And,
    Not,
    Or,
    TagEq,
    TagIn,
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


@pytest.mark.unit
def test_dedup_keeps_polygon_when_prefer_polygon() -> None:
    """fresh_food_market sets prefer=polygon. A node + a containing
    way of the same supermarket within 25 m → keep the way (polygon)."""
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    fresh_food = next(c for c in cats if c.id == "fresh_food_market")

    # Two records ~5 m apart (≪ 25 m dedup distance):
    node = OsmRecord(
        element_type="node",
        element_id="100",
        tags={"shop": "supermarket"},
        geometry_wkb_hex="aa",
        centroid_lon=12.5000,
        centroid_lat=45.0000,
    )
    way = OsmRecord(
        element_type="way",
        element_id="200",
        tags={"shop": "supermarket"},
        geometry_wkb_hex="bb",
        centroid_lon=12.50005,  # ~4 m east
        centroid_lat=45.00000,
    )
    deduped = _dedup_within_category([(fresh_food, node), (fresh_food, way)])
    assert len(deduped) == 1
    kept = deduped[0][1]
    assert kept.element_type == "way", "prefer=polygon should keep the way"


@pytest.mark.unit
def test_dedup_keeps_node_when_prefer_node() -> None:
    """pt_any sets prefer=node. A node + a way both tagged as
    public_transport=platform within 30 m → keep the node."""
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    pt_any = next(c for c in cats if c.id == "pt_any")
    node = OsmRecord(
        element_type="node",
        element_id="1",
        tags={"highway": "bus_stop"},
        geometry_wkb_hex="aa",
        centroid_lon=12.5000,
        centroid_lat=45.0000,
    )
    way = OsmRecord(
        element_type="way",
        element_id="2",
        tags={"highway": "platform"},
        geometry_wkb_hex="bb",
        centroid_lon=12.50005,
        centroid_lat=45.00000,
    )
    deduped = _dedup_within_category([(pt_any, node), (pt_any, way)])
    assert len(deduped) == 1
    assert deduped[0][1].element_type == "node"


@pytest.mark.unit
def test_dedup_does_not_collapse_distant_pois() -> None:
    """Two cafes 500 m apart stay as two separate POIs (≫ 25 m
    dedup distance)."""
    cats = _load_destinations(
        base_path=PACKAGED_YAML, overlay_path=None, preset_registry=None
    )
    cafe = next(c for c in cats if c.id == "cafe")
    a = OsmRecord(
        element_type="node",
        element_id="1",
        tags={"amenity": "cafe"},
        geometry_wkb_hex="aa",
        centroid_lon=12.5000,
        centroid_lat=45.0000,
    )
    b = OsmRecord(
        element_type="node",
        element_id="2",
        tags={"amenity": "cafe"},
        geometry_wkb_hex="bb",
        centroid_lon=12.5060,  # ~500 m east at 45° N
        centroid_lat=45.0000,
    )
    deduped = _dedup_within_category([(cafe, a), (cafe, b)])
    assert len(deduped) == 2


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
