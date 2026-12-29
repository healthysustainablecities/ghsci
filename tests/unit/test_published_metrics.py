"""Publication is opt-in family metadata, inherited across supported grains.

Pin existing API copy and ordering, ensure the builtin roster stays published,
and reject ambiguous family ownership before catalog synchronization.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators._metric_labels import BASIS_NOTES, Group, Topic
from ghsci.indicators.metrics import (
    PORTAL_GRAINS,
    _publication_owners,
    metric_families,
    metric_publications,
    published_metrics,
)
from ghsci.indicators.registry import indicator_registry


@pytest.mark.unit
def test_published_catalog_is_unchanged_by_metadata_consolidation() -> None:
    expected = json.loads(
        (
            Path(__file__).parents[1] / "fixtures/indicators/published_metrics.json"
        ).read_text()
    )
    assert [m.model_dump(mode="json") for m in published_metrics()] == expected


@pytest.mark.unit
def test_multiple_direct_grains_share_one_publication_owner() -> None:
    from ghsci.indicators import IndicatorRegistry, MetricPublication
    from tests.unit.test_indicator_contract_regressions import numeric_spec

    local = IndicatorRegistry()
    publication = MetricPublication(
        label="Example",
        summary="Example quantity.",
        unit_label="people",
    )
    for slug, grain, copy in [
        ("example_grid", "grid_cell", publication),
        ("example_region", "region", None),
    ]:

        def kernel(*args):
            return []

        kernel.__indicator_spec__ = numeric_spec(
            slug=slug,
            result_grain=grain,
            metric_family="example_family",
            category="city_profile",
            publication=copy,
        )
        local.register(kernel)
    assert metric_publications(local) == {"example_family": publication}
    local.to_manifest()

    # Declaring even identical metadata twice makes ownership ambiguous.
    local.get("example_region").__indicator_spec__ = local.get_spec(
        "example_region"
    ).model_copy(update={"publication": publication})
    with pytest.raises(ValueError, match="one owner"):
        local.to_manifest()


@pytest.mark.unit
def test_publication_rejects_unknown_topic() -> None:
    """A published metric's topic is its owner's ``category``: an unknown one is
    refused, and so is a publication with none."""
    from ghsci.indicators import MetricPublication
    from tests.unit.test_indicator_contract_regressions import numeric_spec

    publication = MetricPublication(
        label="Example", summary="Example", unit_label="people"
    )
    with pytest.raises(ValueError, match="category"):
        numeric_spec(category="unknown", publication=publication)
    with pytest.raises(ValueError, match="needs a category"):
        numeric_spec(publication=publication)


@pytest.mark.unit
def test_label_table_matches_published_families_exactly() -> None:
    """Both directions: no published family without copy, no copy without a family.

    This is the anti-staleness gate. A one-directional check would let orphaned rows
    accumulate after a family is renamed or retired."""
    published = {m.key for m in published_metrics()}
    documented = set(metric_publications())

    assert not (published - documented), (
        "published families without a publication declaration: "
        f"{sorted(published - documented)}"
    )
    assert not (documented - published), (
        "Declarations for families that are not published (renamed or "
        f"retired?): {sorted(documented - published)}"
    )


@pytest.mark.unit
def test_a_family_is_published_iff_it_has_a_portal_grain_and_copy() -> None:
    """Asserts the RULE, not the roster.

    Publication needs both a member at a portal grain and a publication
    declaration; a family missing either is dropped. Stated this way the distance
    producers and the grid's own cell area fall out on their own, and a future
    indicator is published or not without anyone editing a list."""
    published = {m.key for m in published_metrics()}
    declared = set(metric_publications())
    for family in metric_families():
        grains = {g.grain for g in family.grains}
        has_portal_grain = bool(grains & set(PORTAL_GRAINS))
        assert (family.key in published) == (
            has_portal_grain and family.key in declared
        ), f"{family.key}: grains {sorted(grains)}, declared={family.key in declared}"


@pytest.mark.unit
def test_distance_producers_and_cell_area_are_the_only_things_dropped() -> None:
    """The rule's observable consequence today — a canary on the rule's *effect*.

    Distances are compute intermediates: the reference tool never persists or
    reports one. The grid cell's area is the densities' denominator, the grid's
    own geometry rather than a reading of the place. If this list ever changes,
    the publication rule has started swallowing something users can see."""
    published = {m.key for m in published_metrics()}
    dropped = sorted(
        f.key
        for f in metric_families()
        # Outside the portal by design: an area's figures are read in its own panel.
        if f.key not in published and f.grains[0].grain != "custom_area"
    )
    assert dropped == [
        "grid_area_sqkm",
        # One card per idea: computed, not listed (the four simple averages and the
        # two stop-source access cards).
        "mean_daily_living",
        "mean_nh_intersection_density",
        "mean_nh_pop_density",
        "mean_walkability",
        "sp_access_pt_gtfs_any_score",
        "sp_access_pt_osm_any_score",
        "sp_distance_bar_m",
        "sp_distance_cafe_m",
        "sp_distance_convenience_m",
        "sp_distance_fast_food_m",
        "sp_distance_food_court_m",
        "sp_distance_fresh_food_market_m",
        "sp_distance_large_public_green_space_m",
        "sp_distance_pt_gtfs_any_m",
        "sp_distance_pt_gtfs_freq_20_m",
        "sp_distance_pt_gtfs_freq_30_m",
        "sp_distance_pt_osm_any_m",
        "sp_distance_pub_m",
        "sp_distance_public_open_space_any_m",
        "sp_distance_public_open_space_large_m",
        "sp_distance_restaurant_m",
    ]


@pytest.mark.unit
def test_each_published_grain_carries_a_truthful_unit_label() -> None:
    """``unit_label`` moved onto ``PublishedGrain`` (as this test's predecessor
    prescribed) the day the access families started spanning units: the grid
    member is a per-cell score (``score_0_100``) while the region member is a
    population share (``percent_0_100``), and one phrase cannot describe both.

    The invariant now: every grain carries a phrase; a family whose members
    share one unit uses the family phrase everywhere; a family spanning units
    must give its grid member its own phrase (``MetricLabel.grid_unit_label``)."""
    specs = {s.slug: s for s in indicator_registry.all_specs()}
    for metric in published_metrics():
        units = {specs[g.slug].unit for g in metric.grains}
        by_grain = {g.grain: g.unit_label for g in metric.grains}
        for grain, phrase in by_grain.items():
            assert phrase, f"{metric.key}/{grain} has no unit_label"
        if len(units) == 1:
            assert set(by_grain.values()) == {metric.unit_label}, metric.key
        elif "grid_cell" in by_grain and "region" in by_grain:
            assert by_grain["grid_cell"] != by_grain["region"], (
                f"{metric.key} spans units {units} but reuses one phrase — "
                "set MetricLabel.grid_unit_label"
            )
            assert by_grain["region"] == metric.unit_label, metric.key


@pytest.mark.unit
def test_what_is_measured_on_the_squares_says_so() -> None:
    """Urban heat averages every input over 1 km squares (the published scale) and
    builds its scores and index on them: about a hundred cells share one value.
    "Measured directly for this area" was false of those maps, and the squares on the
    map read as a fault."""
    note = BASIS_NOTES["per_km_square"]
    seen = 0
    for metric in published_metrics():
        for grain in metric.grains:
            on_squares = metric.topic == "urban_heat" and grain.grain == "grid_cell"
            seen += on_squares
            assert (grain.basis_note == note) == on_squares, (metric.key, grain.grain)
    assert seen >= 6


@pytest.mark.unit
def test_region_rollups_are_reported_as_population_weighted() -> None:
    """A grain's method line must match how the number was actually formed.

    Every ``pop_*`` region rollup is a coverage-weighted population mean, so its
    basis note has to say so — that sentence is what replaces a raw row count in the
    panel, and a wrong one is worse than none."""
    for metric in published_metrics():
        for grain in metric.grains:
            if grain.slug.startswith("pop_pct_") or grain.slug in {
                "pop_daily_living",
                "pop_walkability",
                "pop_nh_pop_density",
                "pop_nh_intersection_density",
            }:
                assert grain.basis_note == BASIS_NOTES["per_person"], (
                    f"{grain.slug} is a population-weighted rollup but reports "
                    f"{grain.basis_note!r}"
                )


@pytest.mark.unit
def test_topics_are_a_closed_vocabulary_and_every_one_is_used() -> None:
    topic_labels = {topic.label for topic in Topic}
    used = {m.topic_label for m in published_metrics()}
    assert used <= topic_labels
    assert used == topic_labels, (
        f"Topic declares headings nothing publishes under: {sorted(topic_labels - used)}"
    )
    # Each metric carries its topic's key beside the heading it names.
    heading = {topic.value: topic.label for topic in Topic}
    assert all(heading[m.topic] == m.topic_label for m in published_metrics())


@pytest.mark.unit
def test_every_published_metric_has_its_own_place() -> None:
    """A new indicator that names no place, or another's, fails here."""
    places = [
        (owner.category, owner.publication.group, owner.publication.order)
        for owner in _publication_owners().values()
        if owner.publication is not None
    ]
    assert all(order >= 1 for *_, order in places)
    assert len(set(places)) == len(places)


@pytest.mark.unit
def test_the_catalogue_is_in_display_order() -> None:
    by_topic: dict[str, list[tuple[str | None, str]]] = {}
    for m in published_metrics():
        by_topic.setdefault(m.topic, []).append((m.group, m.short_label))
    assert list(by_topic) == [
        "access",
        "walkability",
        "green_space",
        "urban_heat",
        "city_profile",
    ]
    assert by_topic["access"][:5] == [
        ("food_shops", "Food market"),
        ("food_shops", "Convenience store"),
        ("public_transport", "Any stop"),
        ("public_transport", "Every 20 minutes or better"),
        ("public_transport", "Every 30 minutes or better"),
    ]
    assert by_topic["walkability"][:4] == [
        (None, "Walkability index"),
        (None, "All daily needs nearby"),
        (None, "Number of daily needs nearby"),
        ("density", "Neighbourhood population density"),
    ]


@pytest.mark.unit
def test_every_group_is_used_in_one_topic() -> None:
    topics: dict[str, set[str]] = {}
    for m in published_metrics():
        if m.group:
            topics.setdefault(m.group, set()).add(m.topic)
    assert set(topics) == {g.value for g in Group}
    assert all(len(used) == 1 for used in topics.values())


@pytest.mark.unit
@pytest.mark.parametrize("locale", ["en", "es"])
def test_no_two_metrics_share_a_short_name(locale: str) -> None:
    """Settings and the downloads list them all, each tick named by it."""
    from ghsci.api.vocabulary import localized_metrics

    metrics = localized_metrics(published_metrics(), locale)
    names = [m.short_label for m in metrics]
    assert len(set(names)) == len(names)
    assert not set(names) & {m.topic_label for m in metrics}


# Terms that name the machinery rather than the thing measured. A label or summary
# containing one has leaked the implementation into the portal — which is exactly
# what this whole projection exists to stop, and it regressed that way before.
_JARGON = re.compile(
    r"sample_point|grid_cell|result_grain|z-score|Dijkstra|parent_type_slug|"
    r"population_total|percent_0_100|score_0_100|`|<=|>=",
    re.I,
)


@pytest.mark.unit
def test_published_copy_has_no_jargon() -> None:
    offenders: list[str] = []
    for key, copy in metric_publications().items():
        for field, text in (
            ("label", copy.label),
            ("summary", copy.summary),
            ("unit_label", copy.unit_label),
        ):
            match = _JARGON.search(text)
            if match:
                offenders.append(f"{key}.{field}: {match.group(0)!r} in {text!r}")
    assert not offenders, "portal copy leaks implementation terms:\n  " + "\n  ".join(
        offenders
    )


@pytest.mark.unit
def test_labels_are_grain_neutral() -> None:
    """A label names the concept, not one of its surfaces.

    The old derived names read "Grid-cell mean local-neighbourhood population
    density" — wrong the moment the reader looked at the city figure. Since each
    metric is both a map surface and a city number, a label naming either is wrong
    half the time."""
    grainy = re.compile(r"\bgrid[- ]cell|\bregional\b|\bper grid\b", re.I)
    offenders = [
        f"{key}: {copy.label!r}"
        for key, copy in metric_publications().items()
        if grainy.search(copy.label)
    ]
    assert not offenders, "labels name a grain:\n  " + "\n  ".join(offenders)


@pytest.mark.unit
def test_summaries_are_one_short_sentence() -> None:
    """The picker wraps the summary rather than truncating it, so the constraint is
    the reader's attention, not the row width: one sentence, straight to the point.

    A hard ceiling is the only part of "keep it short" a test can hold; the cap is
    set just above the longest current entry so drift is caught while it is still
    one sentence long."""
    for key, copy in metric_publications().items():
        assert copy.summary.endswith("."), f"{key} summary is not a sentence"
        assert len(copy.summary) <= 100, (
            f"{key} summary is {len(copy.summary)} chars; keep it to one short sentence"
        )
        assert copy.label == copy.label.strip()
        assert not copy.label.endswith("."), f"{key} label is a sentence, not a title"


#: The 2026-12-20 category review: which published metrics Analysis leaves out
#: unless a project shows them. Everything else is shown.
HIDDEN_BY_DEFAULT = {
    # Walkability: the 25-city comparisons
    "z_local_daily_living",
    "z_local_nh_population_density",
    "z_local_nh_intersection_density",
    "all_cities_walkability",
    "all_cities_walkability_above_median",
    "all_cities_walkability_below_median",
    # City profile: study-region facts, not results
    "sample_point_count",
    "region_area_sqkm",
    "region_population",
    "intersection_count",
    "intersections_per_sqkm",
    # Urban heat: the index's coverage check
    "pct_urban_heat_guhvi_measured",
}


@pytest.mark.unit
def test_hidden_by_default_is_exactly_the_reviewed_set() -> None:
    hidden = {m.key for m in published_metrics() if m.default_display == "hidden"}
    assert hidden == HIDDEN_BY_DEFAULT


@pytest.mark.unit
def test_default_display_needs_a_publication() -> None:
    from tests.unit.test_indicator_contract_regressions import numeric_spec

    with pytest.raises(ValueError, match="default_display needs a publication"):
        numeric_spec(default_display="hidden")


@pytest.mark.unit
def test_the_overview_topics_name_published_metrics() -> None:
    """The Overview's topics read their figures and maps by slug (``topics.ts``). One
    not found is left out, so a renamed one would go unnoticed."""
    home = Path(__file__).parents[2] / "svelte/src/lib/components/project/home"
    source = (home / "topics.ts").read_text(encoding="utf-8")
    slugs = {(g.grain, g.slug) for metric in published_metrics() for g in metric.grains}

    walks = re.findall(r"walkTo\(\s*'(\w+)'", source)
    figures = {f"pop_pct_access_500m_{key}_score" for key in walks}
    figures |= set(re.findall(r"^const [A-Z_]+ = '(\w+)';", source, re.MULTILINE))
    maps = set(re.findall(r"(?:gridMap\(\s*|grid: )'(\w+)'", source))

    assert len(walks) == 12
    assert len(figures) == 20 and {("region", slug) for slug in figures} <= slugs
    assert len(maps) == 8 and {("grid_cell", slug) for slug in maps} <= slugs
