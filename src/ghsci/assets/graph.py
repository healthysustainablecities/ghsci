"""The project's asset graph: what each node of a run reads.

A read model (ADR 0016). It answers "what would this change affect" before a
run and decides nothing: the runtime reuse keys stay the only authority over
what does work, so a gap here can make the preview wrong but never a result.

Nodes are the units the runtime keys: one per loader of the project's data
preparation plan (``loader:<role>``), one per indicator the project computes
(``indicator:<slug>``), and the report (``report``). Edges are read from the
code itself:

- a loader's ``upstream_loaders``;
- an indicator's inputs, through the loader that produces each feature type it
  reads (the rows, observations and attributes of a type, and the containment
  edges of its rows, are all written by that type's producer), including the
  parent type of a grouped input and the grain of a grouped upstream result;
- an indicator's ``IndicatorResultInput`` dependencies;
- the indicators the report draws (``reports.build.REPORT_SLUGS``).
"""

from __future__ import annotations

import graphlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

REPORT = "report"


def loader_node(role: str) -> str:
    return f"loader:{role}"


def indicator_node(slug: str) -> str:
    return f"indicator:{slug}"


@dataclass(frozen=True)
class AssetGraph:
    """``parents``: each node's direct inputs. ``order``: producers first."""

    parents: Mapping[str, frozenset[str]]
    order: tuple[str, ...]

    def descendants(self, roots: Iterable[str]) -> set[str]:
        """Every node downstream of ``roots``, the roots excluded."""
        children: dict[str, set[str]] = {}
        for node, parents in self.parents.items():
            for parent in parents:
                children.setdefault(parent, set()).add(node)
        seen: set[str] = set()
        stack = list(roots)
        while stack:
            for child in children.get(stack.pop(), ()):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen


def build_graph(
    loader_specs: Mapping[str, Any],
    indicator_specs: Mapping[str, Any],
    report_slugs: Iterable[str],
) -> AssetGraph:
    """The graph over these loaders (by integration role), indicators (by slug)
    and the report. An input whose producer is not among them (an optional
    feature type no loader of this plan writes) has no edge: nothing in the run
    would change it."""
    from ghsci.indicators.idl import IndicatorResultInput

    producer = {
        type_slug: loader_node(role)
        for role, spec in loader_specs.items()
        for type_slug in spec.produces_feature_types
    }
    parents: dict[str, frozenset[str]] = {
        loader_node(role): frozenset(
            loader_node(up) for up in spec.upstream_loaders if up in loader_specs
        )
        for role, spec in loader_specs.items()
    }
    for slug, spec in indicator_specs.items():
        inputs: set[str] = set()
        for inp in spec.inputs.values():
            types = {getattr(inp, "feature_type_slug", None), inp.grouped_by}
            if isinstance(inp, IndicatorResultInput):
                upstream = indicator_specs.get(inp.dependency_indicator_slug)
                if upstream is not None:
                    inputs.add(indicator_node(inp.dependency_indicator_slug))
                    if inp.grouped_by is not None:
                        types.add(upstream.result_grain)
            inputs |= {producer[t] for t in types if t in producer}
        parents[indicator_node(slug)] = frozenset(inputs)
    parents[REPORT] = frozenset(
        indicator_node(slug) for slug in report_slugs if slug in indicator_specs
    )
    return AssetGraph(
        parents=parents,
        order=tuple(graphlib.TopologicalSorter(parents).static_order()),
    )


def project_graph(project_config: Any) -> AssetGraph:
    """The graph of this project: its data preparation plan's loaders, the
    indicators it computes (the catalog minus ``indicators.disabled``), and the
    report. Raises ``UnresolvableConfigError`` for a config no run could
    resolve either."""
    import ghsci.indicators.builtins  # noqa: F401 - the catalog the graph is over
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.config import disabled_slugs
    from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes
    from ghsci.reports.build import REPORT_SLUGS

    specs = [
        cls.__loader_spec__  # type: ignore[attr-defined]
        for cls in planned_loader_classes(project_config)
    ]
    loaders = {spec.integration_role: spec for spec in specs}
    disabled = disabled_slugs(project_config)
    indicators = {
        spec.slug: spec
        for spec in indicator_registry.all_specs()
        if spec.slug not in disabled
    }
    return build_graph(loaders, indicators, REPORT_SLUGS)


__all__ = [
    "REPORT",
    "AssetGraph",
    "build_graph",
    "indicator_node",
    "loader_node",
    "project_graph",
]
