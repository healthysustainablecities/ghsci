"""Metric-family projection over the indicator registry (the consumption side).

A *metric family* is one conceptual indicator viewed across spatial grains — e.g.
"access to fresh food market" at sample_point → grid_cell → region. Coarser grains
are **derived indicators** (an *aggregate edge*: an ``IndicatorResultInput`` that
carries ``grouped_by``), so a family is discovered by walking those edges: a base
indicator plus the transitive closure of its aggregate rollups. Concepts with
several *direct* grains and no aggregate edge between them (population density: a
direct grid indicator + a direct region indicator that is not a rollup of it) are
grouped by an explicit ``IndicatorSpec.metric_family`` tag.

This is a pure read projection; execution stays per-slug. Backs
``GET /api/v1/catalog/metrics`` (consumed by the results explorer's grain selector).
"""

from __future__ import annotations

from collections import defaultdict

from pydantic import BaseModel, ConfigDict

from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.registry import indicator_registry

# Finest → coarsest. ``sample_point`` ⊂ ``grid_cell`` ⊂ ``region``.
_GRAIN_ORDER = {"sample_point": 0, "grid_cell": 1, "region": 2}


class MetricGrainMember(BaseModel):
    """One grain at which a metric is materialized, and the slug that holds it."""

    model_config = ConfigDict(frozen=True)

    grain: str
    slug: str


class MetricFamily(BaseModel):
    """One conceptual indicator across its available spatial grains."""

    model_config = ConfigDict(frozen=True)

    key: str
    """Stable family id: the explicit ``metric_family`` tag, or the base slug."""
    name: str
    category: str | None
    default_grain: str
    """Preferred display grain: ``grid_cell`` (the choropleth) when present, else
    the coarsest available (``region`` KPI, or ``sample_point`` for point-only
    metrics)."""
    grains: list[MetricGrainMember]
    """Members ordered finest → coarsest."""


def _aggregate_parent(spec: IndicatorSpec) -> str | None:
    """The finer-grain slug this spec is an aggregate rollup of, or ``None``.

    An aggregate edge is an ``IndicatorResultInput`` carrying ``grouped_by`` (the
    grain rollup). Non-aggregate composite edges — a threshold score reading a
    distance, a daily-living sum reading its components — are NOT family links:
    they change the *quantity*, not the grain, so they start a new family."""
    for inp in spec.inputs.values():
        if isinstance(inp, IndicatorResultInput) and inp.grouped_by is not None:
            return inp.dependency_indicator_slug
    return None


def _default_grain(grains: list[str]) -> str:
    if "grid_cell" in grains:
        return "grid_cell"
    return max(grains, key=lambda g: _GRAIN_ORDER.get(g, -1))


def _family_name(base_name: str) -> str:
    """A grain-neutral family name from the finest member's name. The base of a
    rollup chain is a sample_point indicator whose name is prefixed "Sample-point "
    (e.g. "Sample-point access to fresh food market"); strip it so the family reads
    as the concept ("Access to fresh food market"). Names without the prefix
    (distances, population density) pass through unchanged."""
    prefix = "sample-point "
    if base_name.lower().startswith(prefix):
        stripped = base_name[len(prefix) :]
        return stripped[:1].upper() + stripped[1:] if stripped else base_name
    return base_name


def metric_families() -> list[MetricFamily]:
    """Project the registry into metric families, sorted by ``key``."""
    specs = {s.slug: s for s in indicator_registry.all_specs()}

    def root(slug: str) -> str:
        seen: set[str] = set()
        cur = slug
        while True:
            parent = _aggregate_parent(specs[cur])
            if parent is None or parent not in specs or parent in seen:
                return cur
            seen.add(cur)
            cur = parent

    family_of = {
        slug: (spec.metric_family or root(slug)) for slug, spec in specs.items()
    }
    groups: dict[str, list[str]] = defaultdict(list)
    for slug, family in family_of.items():
        groups[family].append(slug)

    families: list[MetricFamily] = []
    for key, slugs in groups.items():
        ordered = sorted(
            slugs, key=lambda s: _GRAIN_ORDER.get(specs[s].result_grain, 99)
        )
        base = specs[ordered[0]]  # the finest member carries the family name
        families.append(
            MetricFamily(
                key=key,
                name=_family_name(base.name),
                category=base.category,
                default_grain=_default_grain([specs[s].result_grain for s in ordered]),
                grains=[
                    MetricGrainMember(grain=specs[s].result_grain, slug=s)
                    for s in ordered
                ],
            )
        )
    return sorted(families, key=lambda f: f.key)


__all__ = ["MetricFamily", "MetricGrainMember", "metric_families"]
