"""A project's shown / hidden / off choice per published metric, resolved against
the code defaults and the registry's required dependencies."""

from __future__ import annotations

import pytest

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators.display import off_slugs, resolve_display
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
    assert "local_walkability" not in slugs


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
