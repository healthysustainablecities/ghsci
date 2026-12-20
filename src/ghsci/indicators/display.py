"""Which published metrics a project shows, hides or switches off.

A project's choices (``indicators.display``, keyed by published-metric key) are
resolved against the code default (``IndicatorSpec.default_display``) and the
registry's required dependencies. ``shown`` and ``hidden`` only say whether
Analysis lists a metric; ``off`` stops it being computed, and every published
metric whose portal grains need it, transitively, is off too.

Precedence: explicit ``off`` > cascaded off > explicit ``shown``/``hidden`` >
the code default.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from typing import Literal, cast, get_args

from pydantic import BaseModel, ConfigDict

from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.metrics import metric_families, published_metrics
from ghsci.indicators.planner import catalog_execution_order, required_upstreams
from ghsci.indicators.registry import indicator_registry
from ghsci.storage.errors import UnresolvableConfigError

DisplayState = Literal["shown", "hidden", "off"]
_STATES: frozenset[str] = frozenset(get_args(DisplayState))


class ResolvedDisplay(BaseModel):
    """One published metric's resolved state for a project."""

    model_config = ConfigDict(frozen=True)

    key: str
    display: DisplayState
    default_display: Literal["shown", "hidden"]
    needed_by: list[str]
    """Published metrics that cannot be computed without this one (through any
    unpublished steps between), sorted."""
    off_reason: list[str]
    """When this metric is off because others are: those switched-off metrics,
    sorted. Empty otherwise."""


class _Catalog(BaseModel):
    model_config = ConfigDict(frozen=True)

    order: list[tuple[str, Literal["shown", "hidden"]]]
    slugs_of: dict[str, frozenset[str]]
    """Every slug a reader counts as the metric: its family members and the
    outputs read as the same indicator (``output_of``)."""
    needs: dict[str, frozenset[str]]
    """Metric key → every slug its portal grains need, transitively."""
    steps: list[tuple[str, frozenset[str]]]
    """Each unpublished slug that something reads, consumers first, with the
    slugs that read it (required or optional input)."""


@cache
def _catalog() -> _Catalog:
    """The registry-derived graph; static per process."""
    specs = {s.slug: s for s in indicator_registry.all_specs()}
    family_of = {g.slug: f.key for f in metric_families() for g in f.grains}
    metrics = published_metrics()
    published = {m.key for m in metrics}

    slugs_of: dict[str, set[str]] = {key: set() for key in published}
    for slug, spec in specs.items():
        key = family_of[spec.output_of or slug]
        if key in published:
            slugs_of[key].add(slug)

    closure: dict[str, frozenset[str]] = {}

    def upstream(slug: str) -> frozenset[str]:
        if slug not in closure:
            direct = required_upstreams(specs[slug]) if slug in specs else set()
            found = set(direct)
            for dep in direct:
                found |= upstream(dep)
            closure[slug] = frozenset(found)
        return closure[slug]

    needs = {
        m.key: frozenset().union(*(upstream(g.slug) for g in m.grains)) for m in metrics
    }
    readers: dict[str, set[str]] = {}
    for spec in specs.values():
        for inp in spec.inputs.values():
            if isinstance(inp, IndicatorResultInput):
                readers.setdefault(inp.dependency_indicator_slug, set()).add(spec.slug)
    counted = set().union(*slugs_of.values())
    steps = [
        (slug, frozenset(readers[slug]))
        for slug in reversed(catalog_execution_order())
        if slug not in counted and slug in readers
    ]
    return _Catalog(
        order=[(m.key, m.default_display) for m in metrics],
        slugs_of={k: frozenset(v) for k, v in slugs_of.items()},
        needs=needs,
        steps=steps,
    )


def _valid_choices(choices: Mapping[str, str], *, strict: bool) -> dict[str, str]:
    known = _catalog().slugs_of
    bad_keys = sorted(k for k in choices if k not in known)
    bad_states = sorted(f"{k}={v}" for k, v in choices.items() if v not in _STATES)
    if strict and (bad_keys or bad_states):
        raise UnresolvableConfigError(
            "indicators.display references unknown metric(s) "
            f"{bad_keys} or state(s) {bad_states}"
        )
    return {k: v for k, v in choices.items() if k in known and v in _STATES}


def off_slugs(choices: Mapping[str, str]) -> set[str]:
    """Every slug of every metric :func:`resolve_display` reports off (chosen
    or cascaded, so the run skips exactly what Settings and Analysis call off),
    and every unpublished step whose readers are all off (it serves nothing
    kept). A step nothing reads is left alone. Unknown keys are ignored here:
    :func:`resolve_display` with ``strict=True`` rejects them."""
    catalog = _catalog()
    off = {
        slug
        for key, row in resolve_display(choices, strict=False).items()
        if row.display == "off"
        for slug in catalog.slugs_of[key]
    }
    if off:
        for slug, readers in catalog.steps:
            if readers <= off:
                off.add(slug)
    return off


def resolve_display(
    choices: Mapping[str, str], *, strict: bool
) -> dict[str, ResolvedDisplay]:
    """Each published metric's state, in published order. ``strict`` raises
    ``UnresolvableConfigError`` on an unknown key or state (apply/run); otherwise
    they are dropped (the permissive draft)."""
    catalog = _catalog()
    valid = _valid_choices(choices, strict=strict)
    off_keys = sorted(k for k, v in valid.items() if v == "off")

    resolved: dict[str, ResolvedDisplay] = {}
    for key, default in catalog.order:
        needs = catalog.needs[key]
        reason = [k for k in off_keys if k != key and needs & catalog.slugs_of[k]]
        state = valid.get(key, default)
        display = cast(DisplayState, "off" if reason else state)
        resolved[key] = ResolvedDisplay(
            key=key,
            display=display,
            default_display=default,
            needed_by=sorted(
                other
                for other, _ in catalog.order
                if other != key and catalog.needs[other] & catalog.slugs_of[key]
            ),
            off_reason=[] if state == "off" else reason,
        )
    return resolved


__all__ = ["DisplayState", "ResolvedDisplay", "off_slugs", "resolve_display"]
