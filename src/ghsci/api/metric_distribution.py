"""Which grid metrics have a distribution of residents, for the Analysis map.

A map square's value and the city's figure describe the same people only when the
city figure is an average over residents in the squares' own unit. Then a chart of
the people at each value explains the figure beside it. The rule leaves out a share
of people (its squares are yes/no), a figure measured over land (population
density, green cover) and a metric with no city figure.

:func:`yes_no_slugs` says which squares are yes/no, for the map's legend. Not every
share of people is one: a square's access score is the average of its street points.

It is derived from the published catalog, and lives here rather than in
``ghsci.indicators`` because an edit there puts every stored result out of date.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, ConfigDict

from ghsci.indicators.builtins.walkability_benchmark import load_25city_reference


class DistributionTarget(BaseModel):
    """A value the squares are read against: the walking threshold, by default the
    bundled 25-city reference's (Cerin et al. 2022). A square at the value meets it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float
    share_slug: str
    """The region indicator that holds the share of residents who meet it."""


class MetricDistribution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    city_slug: str
    """The region indicator that holds the average over residents."""
    target: DistributionTarget | None = None


@lru_cache(maxsize=1)
def metric_distributions() -> dict[str, MetricDistribution]:
    """The metrics with a distribution, by the slug of their grid result."""
    from ghsci.indicators._metric_labels import BASIS_NOTES
    from ghsci.indicators.metrics import published_metrics
    from ghsci.indicators.registry import indicator_registry

    units = {spec.slug: spec.unit for spec in indicator_registry.all_specs()}
    targets = _targets()
    found: dict[str, MetricDistribution] = {}
    for metric in published_metrics():
        grains = {grain.grain: grain for grain in metric.grains}
        grid, city = grains.get("grid_cell"), grains.get("region")
        if grid is None or city is None:
            continue
        if (
            city.basis_note == BASIS_NOTES["per_person"]
            and units[grid.slug] == units[city.slug]
        ):
            found[grid.slug] = MetricDistribution(
                city_slug=city.slug, target=targets.get(grid.slug)
            )
    return found


@lru_cache(maxsize=1)
def yes_no_slugs() -> frozenset[str]:
    """The published grid results where every square with a value holds 100 or 0.

    The rule is structural, inferred from the metric's shape and not from its values: a
    test of the square's own values (composite, nothing grouped into it) scored 0 to
    100. A new ungrouped 0 to 100 composite must be checked against the pinned list in
    ``test_the_metrics_whose_squares_are_yes_or_no``."""
    from ghsci.indicators.idl import IndicatorResultInput
    from ghsci.indicators.metrics import published_metrics
    from ghsci.indicators.registry import indicator_registry

    specs = {spec.slug: spec for spec in indicator_registry.all_specs()}
    return frozenset(
        grain.slug
        for metric in published_metrics()
        for grain in metric.grains
        if grain.grain == "grid_cell"
        and (spec := specs[grain.slug]).computation_kind == "composite"
        and spec.unit == "score_0_100"
        and not any(
            isinstance(given, IndicatorResultInput) and given.grouped_by
            for given in spec.inputs.values()
        )
    )


def _targets() -> dict[str, DistributionTarget]:
    from ghsci.indicators.builtins.composites import REFERENCE_FLAGS

    thresholds = load_25city_reference().thresholds
    targets: dict[str, DistributionTarget] = {}
    for flag in REFERENCE_FLAGS:
        if flag.reference != "threshold":
            continue
        threshold = thresholds[flag.base_slug]
        if threshold.relationship != ">=":
            # The class counts put a value at a break in the class above it.
            raise ValueError(
                f"{flag.base_slug}: a distribution target needs '>=', "
                f"not {threshold.relationship!r}"
            )
        targets[flag.base_slug] = DistributionTarget(
            value=threshold.criteria, share_slug=flag.share_slug
        )
    return targets


__all__ = [
    "DistributionTarget",
    "MetricDistribution",
    "metric_distributions",
    "yes_no_slugs",
]
