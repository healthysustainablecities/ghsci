"""One indicator, however many ways it is reported.

A slug is one output of an indicator: a grain, an aggregation or a normalisation of
the same definition. A reader counts the definitions, so the count the Analysis
preview, the run bar and the Overview show is the list the Results panel offers.
"""

from __future__ import annotations

import ghsci.indicators.builtins  # noqa: F401 - the catalog
from ghsci.api.analysis_state import _affected_nodes
from ghsci.assets.graph import indicator_node
from ghsci.assets.impact import Affected
from ghsci.indicators import indicator_registry
from ghsci.indicators.metrics import (
    indicator_outputs,
    indicator_progress,
    published_metrics,
)


def _specs() -> dict:
    return {spec.slug: spec for spec in indicator_registry.all_specs()}


def test_output_of_names_a_registered_slug_that_is_no_output_itself() -> None:
    specs = _specs()
    for slug, spec in specs.items():
        if spec.output_of is not None:
            assert spec.output_of in specs, slug
            assert specs[spec.output_of].output_of is None, slug


def test_every_counted_indicator_is_shown_somewhere() -> None:
    """The count must not promise what no surface shows. A counted indicator is a
    published metric (one declaring ``output_of`` counts as its parent); Analysis
    lists those with a map grain, and the rest need a whole-city figure for the
    Overview and Compare."""
    metrics = {metric.key: metric for metric in published_metrics()}
    counted = set(indicator_outputs(_specs()))
    assert counted <= set(metrics)
    for key in counted:
        grains = {grain.grain for grain in metrics[key].grains}
        assert grains & {"grid_cell", "region"}, key
    city_only = {
        key
        for key in counted
        if all(grain.grain != "grid_cell" for grain in metrics[key].grains)
    }
    assert city_only == {"region_area_sqkm", "urban_heat_land_surface_temp_c"}


def test_an_indicator_holds_every_way_of_reading_it() -> None:
    indicators = indicator_outputs(_specs())
    assert set(indicators["sp_walkability_index"]) == {
        "sp_walkability_index",  # sample point
        "local_walkability",  # map square
        "pop_walkability",  # city, per person
        "mean_walkability",  # city, simple average (computed, not published)
        "area_pop_walkability",  # custom area, per person
        "area_local_walkability",  # custom area, plain mean of the points
    }
    assert set(indicators["intersection_count"]) == {
        "grid_intersection_count",
        "intersection_count",
        "area_intersection_count",  # custom area, count of the points
    }


def test_a_working_step_or_an_unknown_slug_is_not_an_indicator() -> None:
    assert indicator_outputs(["sp_distance_fresh_food_market_m"]) == {}
    assert indicator_outputs(["area_grid_cell_count"]) == {}
    assert indicator_outputs(["a_slug_an_older_run_scheduled"]) == {}


def test_an_indicator_is_done_when_every_scheduled_output_is() -> None:
    assert indicator_progress(
        {
            "sp_distance_convenience_m": "succeeded",  # a working step: not counted
            "grid_intersection_count": "succeeded",
            "intersection_count": "succeeded",
            "area_intersection_count": "running",
            "sp_walkability_index": "succeeded",
            "local_walkability": "succeeded",
        }
    ) == (2, 1)


def test_the_preview_names_an_indicator_once_and_no_working_step() -> None:
    def node(slug: str, status: str, reason: str) -> Affected:
        return Affected(
            node=indicator_node(slug),
            kind="indicator",
            status=status,  # type: ignore[arg-type]
            reason_codes=(reason,),  # type: ignore[arg-type]
        )

    report = Affected(
        node="report",
        kind="report",
        status="will_check",
        reason_codes=("upstream_output_changed",),  # type: ignore[arg-type]
    )
    nodes = _affected_nodes(
        [
            node("sp_distance_convenience_m", "will_update", "settings_changed"),
            node("grid_intersection_count", "will_check", "upstream_output_changed"),
            node("intersection_count", "will_update", "settings_changed"),
            node("area_intersection_count", "will_check", "upstream_output_changed"),
            node("local_walkability", "will_check", "upstream_output_changed"),
            report,
        ]
    )
    assert [(n.node, n.status, n.reason_codes) for n in nodes] == [
        ("report", "will_check", ["upstream_output_changed"]),
        (
            indicator_node("intersection_count"),
            "will_update",
            ["upstream_output_changed", "settings_changed"],
        ),
        (
            indicator_node("sp_walkability_index"),
            "will_check",
            ["upstream_output_changed"],
        ),
    ]
