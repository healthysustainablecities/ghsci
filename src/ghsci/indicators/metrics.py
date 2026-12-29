"""Metric-family projection over the indicator registry (the consumption side).

A *metric family* is one conceptual indicator viewed across spatial grains — e.g.
"access to fresh food market" at sample_point → grid_cell → region. Coarser grains
are **derived indicators** (an *aggregate edge*: an ``IndicatorResultInput`` that
carries ``grouped_by``), so a family is discovered by walking those edges: a base
indicator plus the transitive closure of its aggregate rollups. Concepts with
several *direct* grains and no aggregate edge between them (population density: a
direct grid indicator + a direct region indicator that is not a rollup of it) are
grouped by an explicit ``IndicatorSpec.metric_family`` tag.

``metric_families()`` is structural and complete: every registered slug lands in
exactly one family, which is what makes the published subset below a principled
narrowing rather than an arbitrary list.

``published_metrics()`` is the portal projection — the families narrowed to
:data:`PORTAL_GRAINS` and dressed in the editorial copy from ``_metric_labels``.
It backs ``GET /api/v1/catalog/metrics``. Both are pure read projections;
execution stays per-slug, and every indicator keeps running regardless of whether
the portal indexes it.

``indicator_outputs()`` is the count a reader is given. A family is one quantity
across grains; a *reader's indicator* is one definition, however it is reported, so
it also takes in the metrics that declare ``IndicatorSpec.output_of`` (a simple
average, a per-km² figure, a custom area). Every surface that says how many
indicators there are counts this: the preview, the run bar, the Overview.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict

from ghsci.indicators._metric_labels import (
    BASIS_NOTES,
    GRAIN_LABELS,
    Group,
    MetricLabel,
    Topic,
)
from ghsci.indicators.decorator import IndicatorDefinitionError, IndicatorSpec
from ghsci.indicators.idl import FeatureInput, IndicatorResultInput
from ghsci.indicators.planner import catalog_execution_order, required_upstreams
from ghsci.indicators.registry import IndicatorRegistry, indicator_registry

# Finest → coarsest. ``sample_point`` ⊂ ``grid_cell`` ⊂ ``region``.
_GRAIN_ORDER = {"sample_point": 0, "grid_cell": 1, "region": 2}

PORTAL_GRAINS: tuple[str, ...] = ("grid_cell", "region")
"""The grains eligible for portal publication.

``grid_cell`` paints the choropleth; ``region`` is the city figure. They are
different *roles*, not competing options — which is why nothing here picks a
"preferred" grain. ``sample_point`` is a compute intermediate: the reference
tool's published data dictionary reports at city and grid scale only, and never
reports a distance at all.

A family also needs an explicit publication declaration. Storage policy is
independent: non-portal grains are persisted unless explicitly intermediate.
"""


class MetricGrainMember(BaseModel):
    """One grain at which a metric is materialized, and the slug that holds it."""

    model_config = ConfigDict(frozen=True)

    grain: str
    slug: str


class MetricFamily(BaseModel):
    """One conceptual indicator across its available spatial grains.

    Purely structural — grouping, not presentation. It carried a derived ``name``,
    a ``category`` and a ``default_grain`` until the copy became editorial: a name
    derived by stripping a grain prefix off the finest member was wrong for most
    families, and "preferred grain" stopped meaning anything once the two portal
    grains were understood as different roles rather than alternatives. Reader-facing
    fields live on :class:`PublishedMetric`."""

    model_config = ConfigDict(frozen=True)

    key: str
    """Stable family id: the explicit ``metric_family`` tag, or the base slug."""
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


def _basis(spec: IndicatorSpec) -> str:
    """How this slug's figure was formed — the key into ``BASIS_NOTES``.

    Derived, not declared: a weighted aggregate edge means people were the weight,
    a plain grouped edge means the finer features were averaged evenly (the map
    squares of a city, or the sample points of a map square), and neither means the
    quantity was measured over the feature itself. Five outcomes behind a closed
    enum, so the wording table does not grow when the catalog does."""
    edges = [i for i in spec.inputs.values() if isinstance(i, IndicatorResultInput)]
    if any(e.aggregation == "weighted_mean" for e in edges):
        return "per_person"
    if any(e.grouped_by == "region" for e in edges):
        return "per_square"
    if any(e.grouped_by is not None for e in edges):
        return "per_cell"
    # A heat map is not measured over its own cells: the heat step works on legacy's
    # grid, and every heat value on a cell is that grid's.
    if spec.category is Topic.URBAN_HEAT and spec.result_grain == "grid_cell":
        return "per_km_square"
    return "direct"


def metric_families(registry: IndicatorRegistry | None = None) -> list[MetricFamily]:
    """Project the registry into metric families, sorted by ``key``."""
    registry = indicator_registry if registry is None else registry
    specs = {s.slug: s for s in registry.all_specs()}

    def root(slug: str) -> str:
        seen: set[str] = set()
        cur = slug
        while True:
            parent = _aggregate_parent(specs[cur])
            if parent is None or parent not in specs or parent in seen:
                return cur
            seen.add(cur)
            cur = parent

    # A rollup inherits the tag of its ROOT, not the root's slug. Reading
    # ``spec.metric_family or root(slug)`` filed a tagged base under its tag while its
    # untagged rollups fell back to the root slug — one concept, two families, and the
    # coarser one keyed by a slug that was not a member of it. ``accessibility.py``
    # already documented the intended behaviour. A rollup that carries a tag of its OWN
    # is a different quantity from its base's other rollups (the unweighted regional
    # mean beside the population-weighted one) and keeps it: two region members would
    # otherwise share one family.
    def family_key(slug: str) -> str:
        own = specs[slug].metric_family
        if own and _aggregate_parent(specs[slug]) is not None:
            return own
        return specs[root(slug)].metric_family or root(slug)

    family_of = {slug: family_key(slug) for slug in specs}
    groups: dict[str, list[str]] = defaultdict(list)
    for slug, family in family_of.items():
        groups[family].append(slug)

    families: list[MetricFamily] = []
    for key, slugs in groups.items():
        ordered = sorted(
            slugs, key=lambda s: _GRAIN_ORDER.get(specs[s].result_grain, 99)
        )
        families.append(
            MetricFamily(
                key=key,
                grains=[
                    MetricGrainMember(grain=specs[s].result_grain, slug=s)
                    for s in ordered
                ],
            )
        )
    return sorted(families, key=lambda f: f.key)


class PublishedGrain(BaseModel):
    """One grain of a published metric, named for a reader."""

    model_config = ConfigDict(frozen=True)

    grain: str
    """``grid_cell`` (paints the map) or ``region`` (the city figure)."""
    slug: str
    """The indicator holding this grain's results — the join key to the project's
    indicator listing and to a result set."""
    label: str
    unit_label: str
    """What this grain's number is, in words — the family phrase, unless the
    copy declares a grain-specific one (``MetricLabel.grid_unit_label``)."""
    basis_note: str
    """How this grain's figure was formed, in words."""


class PublishedMetric(BaseModel):
    """One portal metric: a family narrowed to its portal grains, plus its copy."""

    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    """Its full name, for where it stands alone."""
    short_label: str
    """Its name in a list, under the headings of its topic and group."""
    summary: str
    unit_label: str
    topic: str
    """The topic's stable key (``access``, ``city_profile``): what a client groups
    and draws an icon by, whatever language the heading is in."""
    topic_label: str
    """The topic's heading, in the reader's language."""
    group: str | None
    """The stable key of its group inside the topic; null for one directly under it.
    The backend has already sorted by topic, group and place."""
    group_label: str | None
    grains: list[PublishedGrain]
    """``grid_cell`` before ``region``; at least one is always present."""
    default_display: Literal["shown", "hidden"] = "shown"
    """The code default for whether Analysis lists it (the owner's
    ``IndicatorSpec.default_display``); a project may choose otherwise."""


class PublishedMetricsResponse(BaseModel):
    """Body of ``GET /api/v1/catalog/metrics``."""

    model_config = ConfigDict(frozen=True)

    items: list[PublishedMetric]


class ProjectMetric(PublishedMetric):
    """A published metric with one project's choice for it resolved
    (``indicators.display`` over the code default)."""

    display: Literal["shown", "hidden"]
    """``shown``: Analysis lists it. ``hidden``: computed and downloadable, not
    listed."""
    needs_timetables: bool
    """A project without public transport timetables has no figure of it."""


class ProjectMetricsResponse(BaseModel):
    """Body of ``GET /api/v1/projects/{project_id}/metrics``."""

    model_config = ConfigDict(frozen=True)

    items: list[ProjectMetric]


def _publication_owners(
    registry: IndicatorRegistry | None = None,
) -> dict[str, IndicatorSpec]:
    """Each published family's one publication owner: the member that declares its
    copy, not necessarily its root or a member at a portal grain."""
    registry = indicator_registry if registry is None else registry
    specs = {s.slug: s for s in registry.all_specs()}
    owners_by_family: dict[str, IndicatorSpec] = {}
    for family in metric_families(registry):
        owners = [
            specs[g.slug]
            for g in family.grains
            if specs[g.slug].publication is not None
        ]
        if len(owners) > 1:
            raise IndicatorDefinitionError(
                f"metric family {family.key!r}: publication must have one owner, got {[s.slug for s in owners]}"
            )
        if owners:
            owners_by_family[family.key] = owners[0]
    return owners_by_family


def metric_publications(
    registry: IndicatorRegistry | None = None,
) -> dict[str, MetricLabel]:
    """Family metadata derived from definitions; no parallel registration table.

    A family may have multiple direct roots. Metadata belongs to exactly one
    member, not necessarily its root or a member at a portal grain.
    """
    return {
        key: cast(MetricLabel, owner.publication)
        for key, owner in _publication_owners(registry).items()
    }


def published_metrics() -> list[PublishedMetric]:
    """The portal projection: metric families narrowed to :data:`PORTAL_GRAINS` and
    dressed in editorial copy.

    A family needs both a portal grain and a publication declaration. Its
    computation and storage policy do not depend on whether it is published.

    Families opt into publication with one metadata owner. Unpublished research
    definitions remain computable without breaking the catalog endpoint."""
    specs = {s.slug: s for s in indicator_registry.all_specs()}
    owners = _publication_owners()
    topic_rank = {topic: rank for rank, topic in enumerate(Topic)}
    group_rank = {group: rank for rank, group in enumerate((None, *Group))}

    published: list[tuple[tuple[int, int, int], PublishedMetric]] = []
    for family in metric_families():
        if family.key not in owners:
            continue
        owner = owners[family.key]
        # One member a grain, never an intermediate (its values are not stored). A
        # family can hold a second reading at a grain that only its coarser members
        # are formed from: the portal shows the one that declares the copy, else the
        # one a coarser member is formed from (the access score the city share rolls
        # up, not the walking distance beside it).
        parents = {_aggregate_parent(specs[g.slug]) for g in family.grains}
        shown: dict[str, MetricGrainMember] = {}
        for member in sorted(
            family.grains,
            key=lambda g: (g.slug != owner.slug, g.slug not in parents),
        ):
            if (
                member.grain in PORTAL_GRAINS
                and specs[member.slug].result_storage != "intermediate"
            ):
                shown.setdefault(member.grain, member)
        grains = sorted(shown.values(), key=lambda g: _GRAIN_ORDER[g.grain])
        if not grains:
            continue
        copy = cast(MetricLabel, owner.publication)
        # A publication needs a category (``IndicatorSpec``): the metric's topic.
        topic = cast(Topic, owner.category)
        published.append(
            (
                (topic_rank[topic], group_rank[copy.group], copy.order),
                PublishedMetric(
                    key=family.key,
                    label=copy.label,
                    short_label=copy.short_label or copy.label,
                    summary=copy.summary,
                    unit_label=copy.unit_label,
                    topic=topic.value,
                    topic_label=topic.label,
                    group=copy.group.value if copy.group else None,
                    group_label=copy.group.label if copy.group else None,
                    default_display=owner.default_display,
                    grains=[
                        PublishedGrain(
                            grain=g.grain,
                            slug=g.slug,
                            label=GRAIN_LABELS[g.grain],
                            unit_label=(
                                copy.grid_unit_label or copy.unit_label
                                if g.grain == "grid_cell"
                                else copy.unit_label
                            ),
                            basis_note=BASIS_NOTES[_basis(specs[g.slug])],
                        )
                        for g in grains
                    ],
                ),
            )
        )
    # Display order is the backend's to own (the member order of ``Topic`` and
    # ``Group``), so no client ranking table has to agree with it.
    return [metric for _, metric in sorted(published, key=lambda placed: placed[0])]


def metrics_needing_timetables() -> frozenset[str]:
    """The keys of the published metrics a project without public transport timetables
    has no figure of: every slug of theirs requires transit stops, itself or through
    an indicator it requires, so the planner leaves them all out."""
    specs = {s.slug: s for s in indicator_registry.all_specs()}
    needing: set[str] = set()
    for slug in catalog_execution_order():
        reads_stops = any(
            isinstance(given, FeatureInput)
            and given.required
            and given.feature_type_slug == "pt_stop"
            for given in specs[slug].inputs.values()
        )
        if reads_stops or required_upstreams(specs[slug]) & needing:
            needing.add(slug)
    return frozenset(
        metric.key
        for metric in published_metrics()
        if {grain.slug for grain in metric.grains} <= needing
    )


def indicator_outputs(slugs: Iterable[str]) -> dict[str, list[str]]:
    """The indicators a reader counts among ``slugs``, each with its outputs among
    them. A slug with no published indicator is a working step (a distance a score
    reads) or one the catalog no longer holds, and is left out."""
    import ghsci.indicators.builtins  # noqa: F401 - the catalog

    specs = {s.slug: s for s in indicator_registry.all_specs()}
    published = {metric.key for metric in published_metrics()}
    family_of = {g.slug: f.key for f in metric_families() for g in f.grains}
    indicators: dict[str, list[str]] = defaultdict(list)
    for slug in slugs:
        if slug in specs:
            key = family_of[specs[slug].output_of or slug]
            if key in published:
                indicators[key].append(slug)
    return dict(indicators)


def indicator_progress(status_by_slug: Mapping[str, str]) -> tuple[int, int]:
    """``(total, done)`` of a set of task statuses, in indicators: one is done when
    all of its scheduled outputs have succeeded."""
    indicators = indicator_outputs(status_by_slug)
    done = sum(
        all(status_by_slug[slug] == "succeeded" for slug in outputs)
        for outputs in indicators.values()
    )
    return len(indicators), done


__all__ = [
    "PORTAL_GRAINS",
    "PublishedGrain",
    "PublishedMetric",
    "PublishedMetricsResponse",
    "indicator_outputs",
    "indicator_progress",
    "metric_families",
    "metric_publications",
    "metrics_needing_timetables",
    "published_metrics",
]
