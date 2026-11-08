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
        methodology="legacy_v0",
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
        methodology="legacy_v0",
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
        methodology="legacy_v0",
    )
    assert read == [wanted]
    assert [item.slug for item in summary.indicators] == ["area_sqkm"]


def test_overlap_is_a_property_of_the_file() -> None:
    def overlaps(flag: bool) -> bool:
        rows = [_row("a", file_overlaps=flag)]
        return area_summary([], dict, rows, methodology="legacy_v0").file_overlaps

    assert overlaps(True) is True
    assert overlaps(False) is False


def test_a_project_without_areas_is_an_empty_collection() -> None:
    summary = area_summary([], dict, [], methodology="legacy_v0")
    assert summary.features == []
    assert summary.file_overlaps is False


SHARES = {"cell_people_shares": {"c1": 1.0}, "cell_area_shares": {"c1": 1.0}}
TILE = {**SHARES, "file_overlaps": False, "file_covers_region": True}
"""An area of a file that tiles the region: no overlap, full coverage, stored shares."""


def _adds_up(methodology: str | None, *rows: FeatureGeoJSONRow) -> bool:
    summary = area_summary([], dict, list(rows), methodology=methodology)
    return summary.adds_up_to_region


def test_a_tiling_file_adds_up_to_the_region_under_the_ghsci_method() -> None:
    """ADR 0021: every cell's shares across a tiling file's areas add up to its share
    of the region, so the areas' people add up to the city's."""
    tiles = (
        _row("North", **TILE),
        _row("South", **TILE),
    )
    assert _adds_up("legacy_v0", *tiles) is True
    assert _adds_up("v1", *tiles) is True


def test_legacy_4_16_areas_do_not_add_up_to_the_region() -> None:
    """Legacy GHSCI 4.16 counts the region's border cells whole and an area's by
    share, so the areas never add up to the city (ADR 0021, Decision 4)."""
    tiles = (_row("North", **TILE),)
    assert _adds_up("legacy_v4_16", *tiles) is False


def test_overlapping_areas_do_not_add_up_to_the_region() -> None:
    assert (
        _adds_up("legacy_v0", _row("North", **(TILE | {"file_overlaps": True})))
        is False
    )


def test_a_file_covering_only_part_of_the_region_does_not_add_up() -> None:
    """Ruling 18: areas that neither overlap nor cover the whole region leave some of
    its people out, so their sum is short of the city's."""
    partial = TILE | {"file_covers_region": False}
    assert _adds_up("legacy_v0", _row("North", **partial)) is False
    assert _adds_up("v1", _row("North", **partial), _row("South", **partial)) is False


def test_an_area_stored_before_coverage_was_recorded_does_not_add_up() -> None:
    stale = {k: v for k, v in TILE.items() if k != "file_covers_region"}
    assert _adds_up("legacy_v0", _row("North", **stale)) is False


def test_an_area_without_stored_shares_does_not_add_up() -> None:
    """No population configured: the areas take planar shares, which do not tile
    with the region's."""
    rows = (
        _row("North", **TILE),
        _row("South", file_overlaps=False, file_covers_region=True),
    )
    assert _adds_up("legacy_v0", *rows) is False


def test_without_a_known_method_or_areas_nothing_is_claimed() -> None:
    assert _adds_up(None, _row("North", **TILE)) is False
    assert _adds_up("legacy_v0") is False


def test_the_stored_cell_shares_stay_out_of_the_features() -> None:
    """The shares are the kernels' input, up to a megabyte on a city-wide file: the
    map, the list and the CSV read none of them."""
    row = _row("North", **TILE)
    summary = area_summary([], dict, [row], methodology="legacy_v0")
    (properties,) = (feature["properties"] for feature in summary.features)
    assert "cell_people_shares" not in properties
    assert "cell_area_shares" not in properties
    assert properties["analysed_share"] == 0.5
    # Still read for the collection's own claim.
    assert summary.adds_up_to_region is True
