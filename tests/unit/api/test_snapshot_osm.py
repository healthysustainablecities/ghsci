"""What changed in OpenStreetMap between two extracts, as the city's settings read it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import osmium
import pytest
from shapely.geometry import box

from ghsci.api.snapshot_osm import OsmLayerChange, osm_changes
from ghsci.settings import ProjectConfig
from ghsci.settings.examples import las_palmas_2025_reference_template

pytestmark = pytest.mark.unit

AREA = box(0.0, 0.0, 0.02, 0.02)
#: 0.001 degrees at the equator, in kilometres.
STEP = 0.1113
SQUARE = STEP * STEP * 100  # hectares

Nodes = dict[int, tuple[float, float]]
Ways = dict[int, tuple[list[int], dict[str, str]]]

ROAD = {"highway": "residential"}
PARK = {"leisure": "park"}


def _extract(
    path: Path, nodes: Nodes, ways: Ways, tags: dict[int, dict[str, str]] | None = None
) -> Path:
    """An extract with its nodes placed in thousandths of a degree."""
    mutable = osmium.osm.mutable
    with osmium.SimpleWriter(str(path), overwrite=True) as writer:
        for number, (x, y) in sorted(nodes.items()):
            writer.add_node(
                mutable.Node(
                    id=number,
                    location=(x / 1000, y / 1000),
                    tags=(tags or {}).get(number, {}),
                )
            )
        for number, (refs, way_tags) in sorted(ways.items()):
            writer.add_way(mutable.Way(id=number, nodes=refs, tags=way_tags))
    return path


def _config() -> ProjectConfig:
    return las_palmas_2025_reference_template(codename="lpa").model_copy(
        update={"metric_crs": None}  # the area of these tests is in the Atlantic
    )


@pytest.fixture
def changes(tmp_path: Path) -> Any:
    def compare(
        older: tuple[Any, ...], newer: tuple[Any, ...]
    ) -> dict[str, OsmLayerChange]:
        # Not named .pbf by the snapshot's store, which names files by their hash.
        files = [
            _extract(tmp_path / f"{name}.pbf", *side).rename(tmp_path / name)
            for name, side in (("older", older), ("newer", newer))
        ]
        rows = osm_changes(files[0], files[1], area=AREA, config=_config())
        return {row.layer: row for row in rows}

    return compare


def _figures(row: OsmLayerChange) -> list[Any]:
    return [
        pytest.approx(value, rel=5e-3, abs=1e-6) if value is not None else None
        for value in (row.older, row.added, row.removed, row.redrawn, row.newer)
    ]


LINE: Nodes = {1: (1, 1), 2: (2, 1), 3: (3, 1)}


def test_a_street_split_in_two_is_not_a_new_street(changes: Any) -> None:
    older = (LINE, {10: ([1, 2, 3], ROAD)})
    newer = (LINE, {10: ([1, 2], ROAD), 11: ([2, 3], ROAD)})

    streets = changes(older, newer)["streets"]

    assert streets.unit == "km"
    assert [2 * STEP, 0, 0, 0, 2 * STEP] == _figures(streets)


def test_streets_drawn_dropped_and_redrawn(changes: Any) -> None:
    nodes: Nodes = {**LINE, 4: (1, 5), 5: (2, 5), 6: (1, 7), 7: (3, 7)}
    older = (nodes, {10: ([1, 2, 3], ROAD), 12: ([4, 5], ROAD)})
    # The first gains a point off its line, the second goes, a third is new.
    newer = (
        {**nodes, 8: (1.5, 1.001)},
        {10: ([1, 8, 2, 3], ROAD), 13: ([6, 7], ROAD)},
    )

    streets = changes(older, newer)["streets"]

    assert [3 * STEP, 2 * STEP, STEP, STEP, 4 * STEP] == _figures(streets)


def test_a_street_whose_points_moved_is_redrawn(changes: Any) -> None:
    older = (LINE, {10: ([1, 2, 3], ROAD)})
    newer = ({**LINE, 3: (4, 1)}, {10: ([1, 2, 3], ROAD)})

    streets = changes(older, newer)["streets"]

    assert [2 * STEP, 0, 0, 2 * STEP, 3 * STEP] == _figures(streets)


def test_only_what_people_walk_on_inside_the_area_counts(changes: Any) -> None:
    nodes: Nodes = {**LINE, 4: (30, 1), 5: (31, 1)}
    motorway, closed = {"highway": "motorway"}, {**ROAD, "foot": "no"}
    older = (nodes, {10: ([1, 2], ROAD)})
    newer = (
        nodes,
        {
            10: ([1, 2], ROAD),
            11: ([2, 3], motorway),
            12: ([4, 5], ROAD),
            13: ([1, 3], closed),
        },
    )

    streets = changes(older, newer)["streets"]

    assert [STEP, 0, 0, 0, STEP] == _figures(streets)


def test_destinations_are_counted_by_the_kinds_the_settings_name(changes: Any) -> None:
    cafe, bar = {"amenity": "cafe"}, {"amenity": "bar"}
    older = (
        {1: (1, 1), 2: (2, 2), 3: (3, 3), 4: (30, 3)},
        {},
        {1: cafe, 2: cafe, 3: bar, 4: cafe},
    )
    # One café stays, one becomes a bar, the bar moves.
    newer = ({1: (1, 1), 2: (2, 2), 3: (3, 4)}, {}, {1: cafe, 2: bar, 3: bar})

    rows = changes(older, newer)

    assert (rows["cafe"].unit, rows["cafe"].label) == ("count", "Cafe")
    assert _figures(rows["cafe"]) == [2, 0, 1, 0, 1]
    assert _figures(rows["bar"]) == [1, 1, 0, 1, 2]
    assert _figures(rows["pub"]) == [0, 0, 0, 0, 0]


def test_a_shop_drawn_as_a_building_is_one_destination(changes: Any) -> None:
    nodes: Nodes = {1: (1, 1), 2: (2, 1), 3: (2, 2), 4: (1, 2)}
    shop = {"shop": "supermarket", "building": "yes"}

    row = changes((nodes, {}), (nodes, {10: ([1, 2, 3, 4, 1], shop)}))[
        "fresh_food_market"
    ]

    assert _figures(row) == [0, 1, 0, 0, 1]


SQUARES: Nodes = {
    1: (1, 1), 2: (2, 1), 3: (2, 2), 4: (1, 2),
    5: (3, 1), 6: (3, 2),
}  # fmt: skip
WEST, EAST, BOTH = [1, 2, 3, 4, 1], [2, 5, 6, 3, 2], [1, 5, 6, 4, 1]


def test_open_space_is_the_ground_it_covers(changes: Any) -> None:
    older = (SQUARES, {10: (WEST, PARK)})
    # Drawn again as one park over twice the ground, with the old one left inside.
    newer = (SQUARES, {10: (WEST, PARK), 11: (BOTH, PARK)})

    row = changes(older, newer)["open_space"]

    assert row.unit == "ha"
    assert [SQUARE, SQUARE, 0, None, 2 * SQUARE] == _figures(row)


def test_open_space_nobody_may_enter_does_not_count(changes: Any) -> None:
    private = {**PARK, "access": "private"}
    golf = {**PARK, "sport": "golf"}
    older = (SQUARES, {10: (WEST, PARK), 11: (EAST, PARK)})
    newer = (SQUARES, {10: (WEST, PARK), 11: (EAST, private), 12: (EAST, golf)})

    row = changes(older, newer)["open_space"]

    assert [2 * SQUARE, 0, SQUARE, None, SQUARE] == _figures(row)
