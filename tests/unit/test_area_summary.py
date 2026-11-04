"""The area summary: every custom area with its published figures."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from ghsci.api.area_summary import area_summary
from ghsci.api.indicator_service import IndicatorListItem
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.feature import FeatureGeoJSONRow

pytestmark = pytest.mark.unit

SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}


def _item(
    slug: str,
    *,
    result_set_id: UUID | None = None,
    grain: str = "custom_area",
    computed: bool = True,
    value_type: str = "numeric",
) -> IndicatorListItem:
    return IndicatorListItem(
        slug=slug,
        name=slug,
        result_grain=grain,
        computation_kind="composite",
        value_type=value_type,
        unit="index",
        execution_order=1,
        computed=computed,
        result_set_id=result_set_id,
        completed_at=datetime.now(UTC),
    )


def _row(name: str, **attributes: object) -> FeatureGeoJSONRow:
    return FeatureGeoJSONRow(
        id=FeatureId(uuid4()),
        type_slug="custom_area",
        geometry=SQUARE,
        name=name,
        properties={"analysed_share": 0.5, **attributes},
    )


def test_each_area_carries_its_figures_under_their_slugs() -> None:
    north, south = _row("North"), _row("South")
    walkability, people = uuid4(), uuid4()
    values = {
        walkability: {north.id: 1.5, south.id: None},
        people: {north.id: 100.0, south.id: math.nan},
    }
    summary = area_summary(
        [
            _item("area_pop_walkability", result_set_id=walkability),
            _item("area_population", result_set_id=people),
        ],
        lambda rsid: values[rsid],
        [north, south],
    )

    first, second = (feature["properties"] for feature in summary.features)
    assert first["name"] == "North"
    assert first["analysed_share"] == 0.5
    assert first["area_pop_walkability"] == 1.5
    assert first["area_population"] == 100.0
    assert first["_id"] == str(north.id)
    # A figure without a finite value is absent, for the map and the list alike.
    assert "area_pop_walkability" not in second
    assert "area_population" not in second


def test_the_figures_a_map_may_colour_by_name_their_region_twin() -> None:
    twin, count = uuid4(), uuid4()
    summary = area_summary(
        [
            _item("area_pop_walkability", result_set_id=twin),
            _item("area_intersection_count", result_set_id=count),
        ],
        lambda rsid: {},
        [_row("North")],
    )
    assert {i.slug: i.region_slug for i in summary.indicators} == {
        "area_pop_walkability": "pop_walkability",
        "area_intersection_count": None,
    }


def test_only_computed_numeric_figures_of_the_grain_are_read() -> None:
    read: list[UUID] = []
    wanted = uuid4()

    def values_for(rsid: UUID) -> dict[FeatureId, float | None]:
        read.append(rsid)
        return {}

    summary = area_summary(
        [
            _item("area_sqkm", result_set_id=wanted),
            _item("area_population", result_set_id=uuid4(), computed=False),
            _item("area_local_walkability", result_set_id=uuid4(), value_type="text"),
            _item("pop_walkability", result_set_id=uuid4(), grain="region"),
        ],
        values_for,
        [_row("North")],
    )
    assert read == [wanted]
    assert [item.slug for item in summary.indicators] == ["area_sqkm"]


def test_overlap_is_a_property_of_the_file() -> None:
    def overlaps(flag: bool) -> bool:
        return area_summary([], dict, [_row("a", file_overlaps=flag)]).file_overlaps

    assert overlaps(True) is True
    assert overlaps(False) is False


def test_a_project_without_areas_is_an_empty_collection() -> None:
    summary = area_summary([], dict, [])
    assert summary.features == []
    assert summary.file_overlaps is False
