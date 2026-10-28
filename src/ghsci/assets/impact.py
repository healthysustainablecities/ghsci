"""What a change to the settings would make a run do, before the run.

For each phase, the draft is compared with the settings that phase's current
output was built from, node by node, through the same settings identities the
phase fingerprints hash (``loader_settings_identities``,
``indicator_settings_identities``). Then down the asset graph:

- ``will_update``: the node is asked for something else (its own settings, its
  source, a node added or taken away);
- ``will_check``: it reads something that will update, or it was built by other
  code than is deployed. Its runtime key decides; it may well be reused.

A read model (ADR 0016): it never decides what runs. Where it cannot know, it
says ``will_check``, never "unchanged": an output with no build to compare with
counts as one to rebuild.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ghsci.assets.graph import REPORT, AssetGraph, indicator_node, loader_node

AffectedStatus = Literal["will_update", "will_check"]
AffectedKind = Literal["loader", "indicator", "report"]

DATA_PREPARATION = "data_preparation"
INDICATOR_COMPUTATION = "indicator_computation"
REPORT_GENERATION = "report_generation"

# What names the population source (a change there is told apart from a change
# to how the grid is cut).
_POPULATION_SOURCE_KEYS = ("source_path", "fetch", "fetch_country_alpha2", "dataset_id")


# Reasons that reach a node from elsewhere, as against its own.
_INHERITED = frozenset({"upstream_output_changed", "code_changed"})


@dataclass(frozen=True)
class Affected:
    node: str
    kind: AffectedKind
    status: AffectedStatus
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class Built:
    """What a phase's current output was built from: its settings (``None`` when
    it was never built or its snapshot cannot be read) and the deployed code."""

    config: Any | None
    code_version: str | None


def phase_of(node: str) -> str:
    if node.startswith("loader:"):
        return DATA_PREPARATION
    if node.startswith("indicator:"):
        return INDICATOR_COMPUTATION
    return REPORT_GENERATION


def _kind(node: str) -> AffectedKind:
    return {
        DATA_PREPARATION: "loader",
        INDICATOR_COMPUTATION: "indicator",
        REPORT_GENERATION: "report",
    }[phase_of(node)]  # type: ignore[return-value]


def _loader_reason(role: str, before: Any, after: Any) -> str:
    if role == "region":
        return "region_changed"
    if role == "raster_grid" and before is not None and after is not None:
        if any(before.get(k) != after.get(k) for k in _POPULATION_SOURCE_KEYS):
            return "population_source_changed"
    return "settings_changed"


def impact(
    draft: Any,
    built: Mapping[str, Built],
    *,
    code_version: str,
    graph: AssetGraph | None = None,
) -> dict[str, list[Affected]]:
    """Each phase's affected nodes, in run order, for ``draft`` against
    ``built`` (by phase key). Nodes not listed are reused as they are."""
    from ghsci.assets.graph import project_graph
    from ghsci.indicators.config import indicator_settings_identities
    from ghsci.orchestration.resolver.apply_resolution import (
        loader_settings_identities,
    )
    from ghsci.reports.build import report_settings_identity

    graph = graph if graph is not None else project_graph(draft)
    reasons: dict[str, list[str]] = {}
    updates: set[str] = set()

    def update(node: str, reason: str) -> None:
        updates.add(node)
        reasons.setdefault(node, []).append(reason)

    def missing(phase: str) -> bool:
        b = built.get(phase)
        return b is None or b.config is None

    def built_config(phase: str) -> Any:
        return built[phase].config

    # Data preparation: each loader's settings identity, draft against build.
    if missing(DATA_PREPARATION):
        for node in graph.order:
            if phase_of(node) == DATA_PREPARATION:
                update(node, "missing_map_layers")
    else:
        before = loader_settings_identities(built_config(DATA_PREPARATION))
        after = loader_settings_identities(draft)
        gone: list[str] = []
        for role in sorted(before.keys() | after.keys()):
            if before.get(role) != after.get(role):
                update(
                    loader_node(role),
                    _loader_reason(role, before.get(role), after.get(role)),
                )
                if role not in after:
                    gone.append(role)
        if gone:
            # A loader taken away retires what it wrote; what read it in the
            # build reads nothing from it now.
            built_graph = project_graph(built_config(DATA_PREPARATION))
            for node in built_graph.descendants(loader_node(r) for r in gone):
                if node in graph.parents and node not in updates:
                    reasons.setdefault(node, []).append("upstream_output_changed")

    # Indicators: each one's effective params, and the travel mode.
    if missing(INDICATOR_COMPUTATION):
        for node in graph.order:
            if phase_of(node) == INDICATOR_COMPUTATION:
                update(node, "missing_indicator_results")
    else:
        before_config = built_config(INDICATOR_COMPUTATION)
        before = indicator_settings_identities(before_config)
        after = indicator_settings_identities(draft)
        mode_moved = (
            before_config.street_network.profile != draft.street_network.profile
        )
        for slug in after:
            if mode_moved or before.get(slug) != after[slug]:
                update(indicator_node(slug), "indicator_settings_changed")

    # The report: the settings it reads itself.
    if missing(REPORT_GENERATION):
        update(REPORT, "missing_report")
    elif report_settings_identity(
        built_config(REPORT_GENERATION)
    ) != report_settings_identity(draft):
        update(REPORT, "settings_changed")

    for node in graph.descendants(updates):
        if node not in updates:
            reasons.setdefault(node, []).append("upstream_output_changed")

    # Built by other code than is deployed: its key moved if its code did.
    for node in graph.order:
        phase_built = built.get(phase_of(node))
        if (
            node not in updates
            and phase_built is not None
            and phase_built.code_version not in (None, code_version)
        ):
            reasons.setdefault(node, []).append("code_changed")

    by_phase: dict[str, list[Affected]] = {
        DATA_PREPARATION: [],
        INDICATOR_COMPUTATION: [],
        REPORT_GENERATION: [],
    }
    ordered = list(graph.order) + sorted(set(reasons) - set(graph.order))
    for node in ordered:
        if node in reasons:
            by_phase[phase_of(node)].append(
                Affected(
                    node=node,
                    kind=_kind(node),
                    status="will_update" if node in updates else "will_check",
                    # Its own reason first, then what reaches it.
                    reason_codes=tuple(
                        sorted(
                            dict.fromkeys(reasons[node]), key=_INHERITED.__contains__
                        )
                    ),
                )
            )
    return by_phase


__all__ = ["Affected", "AffectedKind", "AffectedStatus", "Built", "impact", "phase_of"]
