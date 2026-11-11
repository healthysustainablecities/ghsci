"""The project's asset graph: what each node of a run reads.

A read model (ADR 0016). It answers "what would this change affect" before a
run and decides nothing: the runtime reuse keys stay the only authority over
what does work, so a gap here can make the preview wrong but never a result.

Nodes are the units the runtime keys: one per loader of the project's data
preparation plan (``loader:<role>``), one per indicator the project computes
(``indicator:<slug>``), and the report (``report``). Edges are read from the
code itself:

- a loader's ``upstream_loaders``, and each of its
  ``optional_upstream_loaders`` the plan includes (``upstream_roles``);
- an indicator's inputs, through the loader that produces each feature type it
  reads (the rows, observations and attributes of a type, and the containment
  edges of its rows, are written by that type's producer), including the parent
  type of a grouped input and the grain of a grouped upstream result, and
  through the loader that declares an observation it reads, which may write on
  another loader's rows (greenness on the region's);
- an indicator's ``IndicatorResultInput`` dependencies;
- the indicators the report draws (``reports.build.report_slugs``), the areas'
  only for a project that reports by them.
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
    from ghsci.loaders.dag import upstream_roles

    producer = {
        type_slug: loader_node(role)
        for role, spec in loader_specs.items()
        for type_slug in spec.produces_feature_types
    }
    observer = {
        key: loader_node(role)
        for role, spec in loader_specs.items()
        for key in spec.produces_observation_keys
    }
    parents: dict[str, frozenset[str]] = {
        loader_node(role): frozenset(
            loader_node(up)
            for up in upstream_roles(spec, loader_specs)
            if up in loader_specs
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
            if (key := getattr(inp, "attribute_key", None)) in observer:
                inputs.add(observer[key])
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
    indicators that plan lets a run compute (``planned_indicator_slugs``), and
    the report. Raises ``UnresolvableConfigError`` for a config no run could
    resolve either."""
    from ghsci.indicators import indicator_registry
    from ghsci.orchestration.resolver.apply_resolution import (
        planned_indicator_slugs,
        planned_loader_classes,
    )
    from ghsci.reports.build import report_slugs

    specs = [
        cls.__loader_spec__  # type: ignore[attr-defined]
        for cls in planned_loader_classes(project_config)
    ]
    loaders = {spec.integration_role: spec for spec in specs}
    indicators = {
        slug: indicator_registry.get_spec(slug)
        for slug in planned_indicator_slugs(project_config)
    }
    areas = project_config.custom_areas
    by_areas = areas is not None and areas.report_by_areas
    return build_graph(loaders, indicators, report_slugs(by_areas=by_areas))


__all__ = [
    "REPORT",
    "AssetGraph",
    "build_graph",
    "indicator_node",
    "loader_node",
    "project_graph",
]
