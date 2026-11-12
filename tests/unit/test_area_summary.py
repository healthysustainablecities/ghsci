"""The area summary: every custom area with its published figures."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from ghsci.api.area_summary import area_summary
from ghsci.api.indicator_service import IndicatorListItem
from ghsci.indicators.builtins.custom_areas import AREA_TWINS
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
        region_population=None,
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
        region_population=None,
        methodology="legacy_v0",
    )
    assert {i.slug: i.region_slug for i in summary.indicators} == {
        "area_pop_walkability": "pop_walkability",
        "area_intersection_count": None,
    }


def test_the_panel_offers_the_twins_and_the_figures_the_report_maps() -> None:
    """Every numeric custom-area figure in the catalog: the panel may offer the
    region twins, read in their twin's words against the city, and the twin-less
    figure the report maps, read in the words of the grid indicator it averages."""
    import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
    from ghsci.indicators import indicator_registry

    every = [
        _item(spec.slug, result_set_id=uuid4())
        for spec in indicator_registry.all_specs()
        if spec.result_grain == "custom_area" and spec.value_type == "numeric"
    ]
    summary = area_summary(
        every,
        lambda rsid: {},
        [_row("North")],
        region_population=None,
        methodology="legacy_v0",
    )
    offered = {
        i.slug: (i.copy_slug, i.region_slug)
        for i in summary.indicators
        if i.copy_slug is not None
    }
    assert offered == {
        **{area: (region, region) for area, region in AREA_TWINS.items()},
        "area_pop_all_cities_walkability": ("all_cities_walkability", None),
    }
    # a count, the population, the z-scores and the sample-point means are not
    assert {"area_intersection_count", "area_population", "area_sqkm"} <= (
        {i.slug for i in summary.indicators} - offered.keys()
    )
    assert not {s for s in offered if s.startswith(("area_pop_z_", "area_local_"))}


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
        region_population=None,
        methodology="legacy_v0",
    )
    assert read == [wanted]
    assert [item.slug for item in summary.indicators] == ["area_sqkm"]


def test_overlap_is_a_property_of_the_file() -> None:
    def overlaps(flag: bool) -> bool:
        rows = [_row("a", file_overlaps=flag)]
        return area_summary(
            [], dict, rows, region_population=None, methodology="legacy_v0"
        ).file_overlaps

    assert overlaps(True) is True
    assert overlaps(False) is False


def test_a_project_without_areas_is_an_empty_collection() -> None:
    summary = area_summary(
        [], dict, [], region_population=None, methodology="legacy_v0"
    )
    assert summary.features == []
    assert summary.file_overlaps is False


def _adds_up(area_people: list[float | None], region_population: float | None) -> bool:
    rows = [_row(f"Area {n}") for n, _ in enumerate(area_people)]
    people = uuid4()
    values = {people: {r.id: p for r, p in zip(rows, area_people, strict=True)}}
    summary = area_summary(
        [_item("area_population", result_set_id=people)],
        lambda rsid: values[rsid],
        rows,
        region_population=region_population,
        methodology="legacy_v0",
    )
    return summary.adds_up_to_region


def test_the_summary_returns_both_populations() -> None:
    rows = [_row("A"), _row("B")]
    people = uuid4()
    values = {people: {rows[0].id: 60.0, rows[1].id: 40.0}}
    summary = area_summary(
        [_item("area_population", result_set_id=people)],
        lambda rsid: values[rsid],
        rows,
        region_population=100.0,
        methodology="legacy_v0",
    )
    assert summary.areas_population == 100.0
    assert summary.region_population == 100.0
    values[people][rows[1].id] = None
    summary = area_summary(
        [_item("area_population", result_set_id=people)],
        lambda rsid: values[rsid],
        rows,
        region_population=None,
        methodology="legacy_v0",
    )
    assert summary.areas_population is None
    assert summary.region_population is None


def test_areas_whose_people_sum_to_the_regions_add_up() -> None:
    assert _adds_up([60.0, 40.0], 100.0) is True
    assert _adds_up([60.0, 40.0], 100.0 * (1 + 1e-7)) is True


def test_areas_short_of_the_region_do_not_add_up() -> None:
    assert _adds_up([60.0, 40.0], 100.0 / 0.999) is False
    assert _adds_up([60.0, 39.9], 100.0) is False


def test_overlapping_areas_summing_above_the_region_do_not_add_up() -> None:
    assert _adds_up([70.0, 60.0], 100.0) is False


def test_without_a_region_population_nothing_is_claimed() -> None:
    assert _adds_up([60.0, 40.0], None) is False
    assert _adds_up([60.0, 40.0], 0.0) is False
    assert _adds_up([60.0, 40.0], math.nan) is False


def test_no_areas_do_not_add_up() -> None:
    assert _adds_up([], 100.0) is False


def test_an_area_without_people_does_not_add_up() -> None:
    assert _adds_up([60.0, None], 60.0) is False
    assert _adds_up([60.0, math.nan], 60.0) is False


def test_the_stored_cell_shares_stay_out_of_the_features() -> None:
    """The shares are the kernels' input, up to a megabyte on a city-wide file: the
    map, the list and the CSV read none of them."""
    row = _row("North", cell_people_shares={"c1": 1.0}, cell_area_shares={"c1": 1.0})
    summary = area_summary(
        [], dict, [row], region_population=None, methodology="legacy_v0"
    )
    (properties,) = (feature["properties"] for feature in summary.features)
    assert "cell_people_shares" not in properties
    assert "cell_area_shares" not in properties
    assert properties["analysed_share"] == 0.5


def _shortfall(
    area_people: list[float | None],
    methodology: str | None,
    *,
    overlaps: bool = False,
    region_population: float | None = 100.0,
) -> str | None:
    rows = [
        _row(f"Area {n}", file_overlaps=overlaps) for n, _ in enumerate(area_people)
    ]
    people = uuid4()
    values = {people: {r.id: p for r, p in zip(rows, area_people, strict=True)}}
    return area_summary(
        [_item("area_population", result_set_id=people)],
        lambda rsid: values[rsid],
        rows,
        region_population=region_population,
        methodology=methodology,
    ).shortfall


def test_the_shortfall_names_why_the_areas_do_not_add_up() -> None:
    assert _shortfall([60.0, 40.0], "legacy_v4_16") is None
    assert _shortfall([70.0, 60.0], "legacy_v4_16", overlaps=True) == "overlap"
    # above the city's but not flagged as overlapping: slivers along shared edges
    assert _shortfall([70.0, 60.0], "legacy_v4_16") == "edge_slivers"
    # legacy GHSCI 4.16 counts the region's border cells whole
    assert _shortfall([60.0, 30.0], "legacy_v4_16") == "border_cells_whole"
    assert _shortfall([60.0, 30.0], "legacy_v0") == "partial"
    assert _shortfall([60.0, 30.0], None) == "partial"


def test_the_methodology_is_required() -> None:
    with pytest.raises(TypeError, match="methodology"):
        area_summary([], dict, [], region_population=None)  # type: ignore[call-arg]


def test_no_shortfall_before_the_populations_are_known() -> None:
    """Not yet computed is not a shortfall: no reason, so no note."""
    assert _shortfall([None, None], "legacy_v0") is None
    assert _shortfall([60.0, None], "legacy_v4_16") is None
    assert _shortfall([60.0, 30.0], "legacy_v0", region_population=None) is None
    assert _shortfall([60.0, 30.0], "legacy_v0", region_population=0.0) is None
    assert _shortfall([60.0, 30.0], "legacy_v4_16", region_population=None) is None
    assert (
        _shortfall([60.0, 30.0], "legacy_v0", overlaps=True, region_population=None)
        is None
    )
