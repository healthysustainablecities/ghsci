"""Tier 2 — the portal projection: which metrics are published, and their copy.

Two things are guarded here, and they fail in opposite directions.

**The rule.** Publication is a predicate — a family with a member at a portal grain
— not a list. Asserting the *rule* rather than today's 19 keys is what keeps the
projection self-maintaining: a new indicator is published or not by construction,
and nobody has to remember to edit a filter.

**The copy.** ``METRIC_LABELS`` is the one editorial artifact in the catalog, so
unlike derived data it can go stale silently. The completeness check below runs in
both directions (a published family with no copy, and copy for a family that no
longer publishes), which is the whole reason ``published_metrics()`` may subscript
the table directly instead of carrying an unreachable fallback branch.
"""

from __future__ import annotations

import re

import pytest

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators._metric_labels import BASIS_NOTES, METRIC_LABELS, TOPICS
from ghsci.indicators.metrics import (
    PORTAL_GRAINS,
    metric_families,
    published_metrics,
)
from ghsci.indicators.registry import indicator_registry


@pytest.mark.unit
def test_label_table_matches_published_families_exactly() -> None:
    """Both directions: no published family without copy, no copy without a family.

    This is the anti-staleness gate. A one-directional check would let orphaned rows
    accumulate after a family is renamed or retired."""
    published = {m.key for m in published_metrics()}
    documented = set(METRIC_LABELS)

    assert not (published - documented), (
        "published families with no entry in METRIC_LABELS: "
        f"{sorted(published - documented)}"
    )
    assert not (documented - published), (
        "METRIC_LABELS entries for families that are not published (renamed or "
        f"retired?): {sorted(documented - published)}"
    )


@pytest.mark.unit
def test_only_families_without_a_portal_grain_are_unpublished() -> None:
    """Asserts the RULE, not the roster.

    Every family the projection drops must be one that has no member at a portal
    grain. Stated this way the distance producers fall out on their own, and a
    future indicator is published or not without anyone editing a list."""
    published = {m.key for m in published_metrics()}
    for family in metric_families():
        grains = {g.grain for g in family.grains}
        if family.key in published:
            assert grains & set(PORTAL_GRAINS), (
                f"{family.key} is published but has no portal grain: {sorted(grains)}"
            )
        else:
            assert not (grains & set(PORTAL_GRAINS)), (
                f"{family.key} has a portal grain {sorted(grains)} but was dropped"
            )


@pytest.mark.unit
def test_distance_producers_are_the_only_thing_dropped() -> None:
    """The rule's observable consequence today — a canary on the rule's *effect*.

    Distances are compute intermediates: the reference tool never persists or
    reports one. If this list ever changes, the publication rule has started
    swallowing something users can see."""
    published = {m.key for m in published_metrics()}
    dropped = sorted(f.key for f in metric_families() if f.key not in published)
    assert dropped == [
        "sp_distance_convenience_m",
        "sp_distance_fresh_food_market_m",
        "sp_distance_pt_stop_headway_le_20_m",
        "sp_distance_pt_stop_headway_le_30_m",
        "sp_distance_pt_stop_m",
        "sp_distance_public_open_space_any_m",
        "sp_distance_public_open_space_large_m",
        "sp_distance_public_transport_osm_m",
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
    topic_labels = {label for _, label in TOPICS}
    used = {m.topic_label for m in published_metrics()}
    assert used <= topic_labels
    assert used == topic_labels, (
        f"TOPICS declares headings nothing publishes under: {sorted(topic_labels - used)}"
    )
    # Each metric carries its topic's key beside the heading it names.
    heading = dict(TOPICS)
    assert all(heading[m.topic] == m.topic_label for m in published_metrics())


@pytest.mark.unit
def test_items_are_ordered_by_topic_then_label() -> None:
    """The backend owns display order, so no client ranking table has to agree."""
    rank = {label: i for i, (_, label) in enumerate(TOPICS)}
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
    for key, copy in METRIC_LABELS.items():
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
        for key, copy in METRIC_LABELS.items()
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
    for key, copy in METRIC_LABELS.items():
        assert copy.summary.endswith("."), f"{key} summary is not a sentence"
        assert len(copy.summary) <= 100, (
            f"{key} summary is {len(copy.summary)} chars; keep it to one short sentence"
        )
        assert copy.label == copy.label.strip()
        assert not copy.label.endswith("."), f"{key} label is a sentence, not a title"
