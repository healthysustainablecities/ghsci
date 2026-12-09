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
from ghsci.indicators._metric_labels import BASIS_NOTES, Topic
from ghsci.indicators.metrics import (
    PORTAL_GRAINS,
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
        "sp_distance_convenience_m",
        "sp_distance_fresh_food_market_m",
        "sp_distance_large_public_green_space_m",
        "sp_distance_pt_gtfs_any_m",
        "sp_distance_pt_gtfs_freq_20_m",
        "sp_distance_pt_gtfs_freq_30_m",
        "sp_distance_pt_osm_any_m",
        "sp_distance_public_open_space_any_m",
        "sp_distance_public_open_space_large_m",
    ]


@pytest.mark.unit
def test_published_grains_are_portal_grains_only() -> None:
    """No sample-point member survives into the payload, at any grain position."""
    for metric in published_metrics():
        assert metric.grains, f"{metric.key} published with no grains"
        for grain in metric.grains:
            assert grain.grain in PORTAL_GRAINS, (
                f"{metric.key} publishes a {grain.grain} member ({grain.slug})"
            )
        # grid_cell before region — the map surface leads, the city figure follows.
        order = [g.grain for g in metric.grains]
        assert order == sorted(order, key=PORTAL_GRAINS.index)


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


SATELLITE_INPUTS = {
    "urban_heat_land_surface_temp_c",
    "urban_heat_land_surface_albedo",
    "urban_heat_ndvi",
    "urban_heat_ndbi",
}


@pytest.mark.unit
def test_a_satellite_input_is_mapped_on_the_cells_own_pixels() -> None:
    """Its published map is what the satellite saw in each cell; its city figure is
    still formed from the squares the index reads, so it does not move."""
    metrics = {metric.key: metric for metric in published_metrics()}
    for slug in SATELLITE_INPUTS:
        # the metric it was, under the key it had
        metric = metrics[slug]
        assert [grain.grain for grain in metric.grains] == ["grid_cell", "region"]
        by_grain = {grain.grain: grain for grain in metric.grains}
        # its map: one, and the cell's own pixels
        assert by_grain["grid_cell"].slug == f"{slug}_cell"
        assert by_grain["grid_cell"].basis_note == BASIS_NOTES["direct"]
        # the city figure it had: the people-weighted mean of the squares' values
        assert by_grain["region"].slug == f"pop_{slug}"
        assert f"{slug}_cell" not in metrics
    # the squares' own values stay computed: the index and the city figure read them
    specs = {spec.slug: spec for spec in indicator_registry.all_specs()}
    for slug in SATELLITE_INPUTS:
        assert specs[slug].publication is None
        assert specs[f"{slug}_cell"].publication is not None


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
            on_squares = (
                metric.topic == "urban_heat"
                and grain.grain == "grid_cell"
                and not grain.slug.endswith("_cell")
            )
            seen += on_squares
            assert (grain.basis_note == note) == on_squares, (metric.key, grain.grain)
    assert seen >= 6


@pytest.mark.unit
def test_every_published_grain_carries_a_derived_basis_note() -> None:
    for metric in published_metrics():
        for grain in metric.grains:
            assert grain.basis_note in BASIS_NOTES.values()
            assert grain.label, f"{metric.key}/{grain.grain} has no grain label"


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
def test_items_are_ordered_by_topic_then_label() -> None:
    """The backend owns display order, so no client ranking table has to agree."""
    rank = {topic.label: i for i, topic in enumerate(Topic)}
    seen = [(rank[m.topic_label], m.label) for m in published_metrics()]
    assert seen == sorted(seen)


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


@pytest.mark.unit
def test_city_area_is_a_city_figure_with_no_map() -> None:
    """The grid cell's area is the grid's own geometry, near-constant across cells:
    the densities' denominator, not the map reading of the city's area. City area
    stays a whole-city figure; the map picker, which paints ``grid_cell`` members,
    never offers it."""
    (city_area,) = [m for m in published_metrics() if m.key == "region_area_sqkm"]
    assert [g.slug for g in city_area.grains] == ["region_area_sqkm"]
    assert all(
        g.slug != "grid_area_sqkm" for m in published_metrics() for g in m.grains
    )
