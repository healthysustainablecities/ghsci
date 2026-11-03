"""Tier 2 — the indicator families' single declarations.

A destination is one registry row (``builtins/destinations.py``), every count of points
and every ratio one row of a ``city_profile`` table, and every indicator has one topic.
These tests pin what those tables say and what each generator makes of a row.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import shapely
from pydantic import ValidationError
from shapely.geometry import box

from ghsci.indicators import indicator_registry
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins import (
    access_scores,
    accessibility,
    city_profile,
    grid_accessibility,
)
from ghsci.indicators.builtins._rollups import ROLLUPS
from ghsci.indicators.builtins._spatial_ops import (
    analysis_region_geometry,
    count_in_polygon,
    points_per_polygon,
)
from ghsci.indicators.builtins.destinations import (
    COUNTED,
    DESTINATIONS,
    ROUTED,
    Access,
    Destination,
)
from ghsci.indicators.decorator import IndicatorDefinitionError, IndicatorSpec
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit


# ---- the registry -----------------------------------------------------------


def test_routed_destinations_route_to_the_features_they_always_did() -> None:
    """The science of each routed destination: which features it is. A change here
    moves every distance, score and share of that destination."""
    assert {d.key: (d.type_slug, d.predicate_kind, d.criterion) for d in ROUTED} == {
        "fresh_food_market": ("poi", "category", "fresh_food_market"),
        "convenience": ("poi", "category", "convenience"),
        "pt_osm_any": ("poi", "category", "pt_any"),
        "public_open_space_any": ("open_space", "all", ""),
        "public_open_space_large": ("open_space", "area_ha_ge", "1.5"),
        "pt_gtfs_any": ("pt_stop", "all", ""),
        "pt_gtfs_freq_30": ("pt_stop", "headway_le", "30"),
        "pt_gtfs_freq_20": ("pt_stop", "headway_le", "20"),
        "large_public_green_space": ("open_space", "area_ha_at_least", "1.0"),
    }
    # ``ROUTED[0]`` is the fresh food market: legacy's first category, and the one
    # tests pick as "a destination".
    assert ROUTED[0].key == "fresh_food_market"


def test_counted_destinations_are_poi_categories() -> None:
    assert [(d.key, d.criterion) for d in COUNTED] == [
        ("fresh_food_market", "fresh_food_market"),
        ("convenience", "convenience"),
        ("pt_osm_any", "pt_any"),
        ("restaurant", "restaurant"),
        ("cafe", "cafe"),
        ("food_court", "food_court"),
        ("fast_food", "fast_food"),
        ("pub", "pub"),
        ("bar", "bar"),
    ]
    assert len({d.key for d in DESTINATIONS}) == len(DESTINATIONS)


def test_a_count_is_only_of_poi_categories() -> None:
    with pytest.raises(ValidationError, match="only POI categories are counted"):
        Destination(
            key="park", type_slug="open_space", predicate_kind="all", count_noun="Parks"
        )


def test_a_destination_must_produce_an_indicator() -> None:
    with pytest.raises(ValidationError, match="produces no indicator"):
        Destination(key="pharmacy")


def test_a_destination_is_a_hashable_routing_key() -> None:
    """The run-scoped nearest-destination cache is keyed on the destination itself, so
    two equal rows must hash equal for the grid and sample-point producers to share one
    Dijkstra."""
    copy = Destination(**ROUTED[0].model_dump())
    assert copy == ROUTED[0] and hash(copy) == hash(ROUTED[0])


def test_one_row_generates_every_member_of_its_families() -> None:
    """A new destination is one row: each generator, called on it, yields its member
    (called directly: ``@indicator`` registration is global, so nothing registers)."""
    pharmacy = Destination(
        key="pharmacy",
        access=Access(
            phrase="pharmacy",
            label="Access to a pharmacy",
            summary="A pharmacy within a 500 m walk.",
        ),
        count_noun="Pharmacies",
    )
    distance, _ = accessibility._build_distance(pharmacy)
    score, _ = access_scores._build(pharmacy)
    grid, _ = grid_accessibility._build_accessibility(pharmacy)
    assert (distance["slug"], score["slug"], grid["slug"]) == (
        "sp_distance_pharmacy_m",
        "sp_access_pharmacy_score",
        "pct_access_500m_pharmacy_score",
    )
    assert distance["name"] == "Distance to nearest pharmacy"
    assert score["inputs"]["distance_m"].dependency_indicator_slug == distance["slug"]

    count = city_profile._destination_count(pharmacy)
    assert (count.grid_slug, count.region_slug) == (
        "grid_dest_count_pharmacy",
        "dest_count_pharmacy",
    )
    per_sqkm, per_10k = city_profile._destination_ratios(pharmacy)
    assert (per_sqkm.slug, per_sqkm.numerator) == (
        "dest_per_sqkm_pharmacy",
        ("count", "dest_count_pharmacy"),
    )
    assert (per_10k.slug, per_10k.numerator, per_10k.scale) == (
        "dest_per_sqkm_per_10kpop_pharmacy",
        ("per_sqkm", "dest_per_sqkm_pharmacy"),
        10_000.0,
    )


# ---- one topic per metric ---------------------------------------------------


def test_every_builtin_has_one_topic_shared_by_its_family() -> None:
    specs = indicator_registry.all_specs()
    assert all(spec.category is not None for spec in specs), [
        spec.slug for spec in specs if spec.category is None
    ]
    topics: dict[str, set[str]] = {}
    for spec in specs:
        topics.setdefault(spec.metric_family or spec.slug, set()).add(
            str(spec.category)
        )
    assert {f: t for f, t in topics.items() if len(t) > 1} == {}


def test_a_rollup_keeps_the_topic_of_what_it_rolls_up() -> None:
    differ = {
        r.slug: (r.category, indicator_registry.get_spec(r.base_slug).category)
        for r in ROLLUPS
        if r.category != indicator_registry.get_spec(r.base_slug).category
    }
    assert differ == {}


def test_a_publication_needs_a_topic() -> None:
    spec = indicator_registry.get_spec("intersections_per_sqkm")
    assert spec.publication is not None
    with pytest.raises(
        (IndicatorDefinitionError, ValidationError), match="needs a category"
    ):
        IndicatorSpec.model_validate({**dict(spec), "category": None})


# ---- ratios -----------------------------------------------------------------


def _ratio(slug: str, numerator: dict, denominator: dict, ctx: object = None) -> dict:
    spec = indicator_registry.get_spec(slug)
    num, den = spec.inputs
    rows = batch_rows(
        getattr(city_profile, slug)(
            ctx or SimpleNamespace(), {num: numerator, den: denominator}, None
        )
    )
    return {row.feature_id: (row.value, row.lineage_json) for row in rows}


def test_a_ratio_is_the_numerator_over_the_scaled_denominator_bit_for_bit() -> None:
    a, b, c, d, e = (uuid4() for _ in range(5))
    got = _ratio(
        "dest_per_sqkm_per_10kpop_restaurant",
        {a: 3.7, b: 0.0, c: 1.0, d: 2.0},
        {a: 379_235.0, b: 12.5, c: 0.0, d: -1.0, e: 5.0},
    )
    # No row where the denominator is missing (``e`` has no numerator, ``d``/``c``
    # a denominator that is not positive). The value is computed as legacy's
    # ``count / area / (pop / 10000.0)``: ``x * 1e4 / pop`` differs in the last bit.
    assert got == {a: (3.7 / (379_235.0 / 10_000.0), {}), b: (0.0, {})}
    assert got[a][0] != 3.7 * 10_000.0 / 379_235.0


def test_a_ratio_rounds_only_where_its_methodology_asks() -> None:
    region = uuid4()
    exact = 379_235.0 / 37.21063115064093
    for version, expected in (
        (
            "legacy_v4_16",
            (float(round(exact)), {"rounding": "whole_number_half_to_even"}),
        ),
        ("v1", (exact, {})),
        ("legacy_v0", (exact, {})),
    ):
        ctx = SimpleNamespace(methodology=resolve_methodology(version))
        got = _ratio(
            "pop_per_sqkm", {region: 379_235.0}, {region: 37.21063115064093}, ctx
        )
        assert got == {region: expected}, version


# ---- shared spatial primitives ----------------------------------------------


def test_each_predicate_counts_a_point_on_the_edge_as_it_says() -> None:
    """DE-9IM: ``contains`` leaves a point on the boundary out, ``covers`` and
    ``intersects`` count it."""
    square = box(0, 0, 1, 1)
    shapely.prepare(square)
    x = np.array([0.5, 1.0, 2.0])  # inside, on the edge, outside
    y = np.array([0.5, 0.5, 0.5])
    assert [
        count_in_polygon(square, x, y, predicate=p)
        for p in ("contains", "covers", "intersects")
    ] == [1, 2, 2]
    with pytest.raises(ValueError, match="unknown predicate"):
        count_in_polygon(square, x, y, predicate="within")  # type: ignore[arg-type]


def test_a_point_on_a_shared_cell_edge_is_in_neither_or_both_cells() -> None:
    cells = np.array([box(0, 0, 1, 1), box(1, 0, 2, 1)])
    points = np.array([[0.5, 0.5], [1.0, 0.5]])
    assert points_per_polygon(points, cells, predicate="contains").tolist() == [1, 0]
    assert points_per_polygon(points, cells, predicate="intersects").tolist() == [2, 1]


def test_the_analysis_region_leaves_out_its_buffered_twin() -> None:
    def row(geometry: object, type_slug: str = "region", **attributes: str):
        return SimpleNamespace(
            type_slug=type_slug,
            geometry_wkb_hex=shapely.to_wkb(geometry, hex=True),
            attributes_json=attributes,
        )

    region = box(0, 0, 1, 1)
    rows = [
        row(region),
        row(box(-1, -1, 2, 2), buffered_from="project_region"),
        row(box(5, 5, 6, 6), type_slug="grid_cell"),
    ]
    assert analysis_region_geometry(rows).equals(region)
    assert analysis_region_geometry(rows[1:]) is None
