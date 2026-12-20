"""A project's shown / hidden / off choice per published metric, resolved against
the code defaults and the registry's required dependencies."""

from __future__ import annotations

import pytest

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators.display import _catalog, off_slugs, resolve_display
from ghsci.indicators.metrics import published_metrics
from ghsci.storage.errors import UnresolvableConfigError

DAILY_LIVING = "sp_daily_living_score"
WALKABILITY = "sp_walkability_index"
Z_DAILY_LIVING = "z_local_daily_living"


@pytest.mark.unit
def test_defaults_when_no_choices() -> None:
    resolved = resolve_display({}, strict=True)
    assert resolved["all_cities_walkability"].display == "hidden"
    assert resolved[WALKABILITY].display == "shown"
    assert resolved[WALKABILITY].default_display == "shown"


@pytest.mark.unit
def test_project_choice_beats_default() -> None:
    resolved = resolve_display({"all_cities_walkability": "shown"}, strict=True)
    assert resolved["all_cities_walkability"].display == "shown"
    assert resolved["all_cities_walkability"].default_display == "hidden"


@pytest.mark.unit
def test_off_expands_to_every_slug_of_the_metric() -> None:
    slugs = off_slugs({DAILY_LIVING: "off"})
    # Every grain, and the outputs read as the same indicator (the simple mean,
    # the custom-area readings).
    assert {
        "sp_daily_living_score",
        "local_daily_living",
        "pop_daily_living",
        "mean_daily_living",
        "area_local_daily_living",
        "area_pop_daily_living",
    } <= slugs
    # Walkability needs daily living, so it is cascaded off and skipped too.
    assert "local_walkability" in slugs


@pytest.mark.unit
def test_off_cascades_with_reason_even_when_dependent_is_hidden() -> None:
    resolved = resolve_display({DAILY_LIVING: "off"}, strict=True)
    assert resolved[DAILY_LIVING].display == "off"
    assert resolved[DAILY_LIVING].off_reason == []
    for dependent in (WALKABILITY, Z_DAILY_LIVING, "all_cities_walkability"):
        assert resolved[dependent].display == "off", dependent
        assert resolved[dependent].off_reason == [DAILY_LIVING], dependent
    # A project choice on the dependent does not keep it alive.
    again = resolve_display({DAILY_LIVING: "off", WALKABILITY: "shown"}, strict=True)
    assert again[WALKABILITY].display == "off"


@pytest.mark.unit
def test_needed_by_lists_dependents_through_unpublished_steps() -> None:
    resolved = resolve_display({}, strict=True)
    assert WALKABILITY in resolved[DAILY_LIVING].needed_by
    assert "all_cities_walkability" in resolved[DAILY_LIVING].needed_by
    assert DAILY_LIVING not in resolved[DAILY_LIVING].needed_by
    assert resolved[DAILY_LIVING].needed_by == sorted(resolved[DAILY_LIVING].needed_by)


@pytest.mark.unit
def test_result_follows_published_order() -> None:
    assert list(resolve_display({}, strict=True)) == [
        m.key for m in published_metrics()
    ]


@pytest.mark.unit
def test_unknown_key_or_state_strict_raises_lenient_drops() -> None:
    with pytest.raises(UnresolvableConfigError, match="gone_metric"):
        resolve_display({"gone_metric": "off"}, strict=True)
    with pytest.raises(UnresolvableConfigError, match="maybe"):
        resolve_display({WALKABILITY: "maybe"}, strict=True)
    lenient = resolve_display(
        {"gone_metric": "off", WALKABILITY: "maybe"}, strict=False
    )
    assert "gone_metric" not in lenient
    assert lenient[WALKABILITY].display == "shown"
    assert off_slugs({"gone_metric": "off"}) == set()


@pytest.mark.unit
def test_an_unpublished_step_stops_once_everything_reading_it_is_off() -> None:
    # The walking distance to a bar is read only by the bar access score.
    assert "sp_distance_bar_m" in off_slugs({"sp_access_bar_score": "off"})
    assert "sp_distance_bar_m" not in off_slugs({})
    # Through a chain: the OSM-only stop distance feeds only the OSM-only score,
    # which feeds only "any public transport".
    pt_off = off_slugs({"sp_access_pt_any_score": "off"})
    assert {"sp_access_pt_osm_any_score", "sp_distance_pt_osm_any_m"} <= pt_off
    # The grid density divides by the cell area: switching one density off
    # leaves the area computing for the other.
    assert "grid_area_sqkm" not in off_slugs({"population_density": "off"})
    # A step nothing reads is never switched off by a choice.
    assert "area_grid_cell_count" not in off_slugs(
        {m.key: "off" for m in published_metrics()}
    )


@pytest.mark.unit
def test_a_metric_shown_off_by_cascade_is_not_computed_at_any_grain() -> None:
    """What Settings and Analysis call off is exactly what the run skips: the
    region area switched off takes population density with it, grid grain too."""
    choices = {"region_area_sqkm": "off"}
    resolved = resolve_display(choices, strict=True)
    assert resolved["population_density"].display == "off"
    skipped = off_slugs(choices)
    for key, row in resolved.items():
        if row.display == "off":
            assert _catalog().slugs_of[key] <= skipped, key
    assert "population_per_sqkm" in skipped
