"""The destination registry: every destination is routed; counts are retired."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

import ghsci.indicators.builtins  # noqa: F401 - the catalog
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins import destinations as d

pytestmark = pytest.mark.unit

_WHO_YAML = (
    Path(d.__file__).resolve().parents[2] / "loaders" / "data" / "who_destinations.yaml"
)
FOOD_DRINK = {"restaurant", "cafe", "food_court", "fast_food", "pub", "bar"}


def test_every_destination_is_routed() -> None:
    assert d.ROUTED == d.DESTINATIONS
    assert all(dest.access is not None for dest in d.DESTINATIONS)


def test_food_and_drink_are_routed_with_neutral_copy() -> None:
    rows = {dest.key: dest for dest in d.DESTINATIONS}
    assert FOOD_DRINK <= rows.keys()
    for key in FOOD_DRINK:
        text = f"{rows[key].access.label} {rows[key].access.summary}".lower()
        assert "good" not in text and "healthy" not in text


def test_count_api_is_gone() -> None:
    for name in (
        "COUNTED",
        "count_slug",
        "grid_count_slug",
        "per_sqkm_slug",
        "per_sqkm_per_10kpop_slug",
    ):
        assert not hasattr(d, name)


def test_poi_rows_match_the_bundled_categories_and_keys_are_unique() -> None:
    """A category the POI loader classifies but no row describes would be ingested
    and never routed; a row for a category it no longer has would route nothing."""
    bundled = [c["id"] for c in yaml.safe_load(_WHO_YAML.read_text())["categories"]]
    assert sorted(
        dest.criterion
        for dest in d.DESTINATIONS
        if dest.type_slug == "poi" and dest.predicate_kind == "category"
    ) == sorted(bundled)
    assert len({dest.key for dest in d.DESTINATIONS}) == len(d.DESTINATIONS)


def test_no_destination_count_slug_or_topic_left() -> None:
    specs = list(indicator_registry.all_specs())
    assert not [s.slug for s in specs if re.search(r"dest_count|dest_per_sqkm", s.slug)]
    assert all(str(s.category) != "destinations" for s in specs)


def test_food_and_drink_get_the_full_access_family() -> None:
    slugs = {s.slug for s in indicator_registry.all_specs()}
    for key in FOOD_DRINK:
        assert {
            f"sp_distance_{key}_m",
            f"sp_access_{key}_score",
            f"pct_access_500m_{key}_score",
            f"pop_pct_access_500m_{key}_score",
            f"area_pop_pct_access_500m_{key}_score",
        } <= slugs


def test_no_grid_distance_slugs() -> None:
    assert not [
        s.slug
        for s in indicator_registry.all_specs()
        if s.slug.startswith("grid_distance_")
    ]
