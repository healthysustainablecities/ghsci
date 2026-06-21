"""Recompute-on-read for transitive containment relationships.

The materialized ``feature_relationship_closure`` table was removed (it had
zero production readers and was the riskiest, most-duplicated code in the
storage layer — see ``docs/ARCH_REMEDIATION_PLAN_2026-06-14.md`` P1-03').
Transitive descendants/ancestors are now recomputed on read by walking the
base ``feature_relationship`` edges, and cycle prevention on write walks the
same base edges.

Two pure, storage-agnostic containment-closure helpers:

* :func:`bfs_closure` — BFS over an effective edge set; the scenario overlay
  calls it to walk the post-delta edges in Python. The duckdb adapter's baseline
  closure reads use an equivalent recursive CTE in SQL (see
  ``feature_relationship``); the per-port contract tests cover each path.
* :func:`assert_acyclic_containment` — walk-up cycle check over the
  one-parent-per-child containment forest, used by both write paths.

Containment hierarchies are shallow (region → grid_cell → sample_point,
depth ≤ 2 per ``06_CANONICAL_DATA_MODEL.md``) and single-city scale, so a
read-time walk is sub-millisecond.
"""

from __future__ import annotations

from typing import Literal
from uuid import uuid4

from ghsci.storage.errors import CycleDetectedError
from ghsci.storage.ids import FeatureId, RelationshipId, ScenarioId
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipRow,
)

Direction = Literal["descendants", "ancestors"]


def assert_acyclic_containment[K](
    parent_of: dict[K, K],
    parent: K,
    child: K,
    *,
    context: dict[str, str],
) -> None:
    """Raise ``CycleDetectedError`` if adding the edge ``parent → child`` would
    create a cycle in a one-parent-per-child containment forest.

    A cycle is created iff ``child`` is already an ancestor of ``parent`` —
    walk up ``parent``'s ancestor chain via ``parent_of`` and raise if we reach
    ``child``. ``parent_of`` maps each child to its current parent (base edges,
    plus earlier edges in the same batch for intra-batch dependency chains).
    Self-loops are rejected upstream, so ``parent != child`` here.
    """
    cur: K | None = parent
    seen: set[K] = set()
    while cur is not None and cur not in seen:
        if cur == child:
            raise CycleDetectedError(
                "containment cycle would be created", context=context
            )
        seen.add(cur)
        cur = parent_of.get(cur)


def bfs_closure(
    effective: list[RelationshipRow],
    *,
    source: FeatureId,
    direction: Direction,
    relationship_kind: RelationshipKind,
    scenario_id: ScenarioId | None = None,
    max_depth: int | None = None,
    cycle_message: str = "containment closure walk closes a cycle",
) -> list[RelationshipRow]:
    """BFS from ``source`` over the effective edge set; return one synthesized
    ``RelationshipRow`` per reachable (source, node) pair.

    ``direction="descendants"`` follows ``parent → child`` (the result rows
    report ``source`` as parent); ``"ancestors"`` follows ``child → parent``.
    ``max_depth`` caps the walk inclusively. A revisit raises
    ``CycleDetectedError`` (the baseline graph is acyclic by construction, so
    this only fires for scenario overlays that introduce a cycle).
    """
    adj: dict[FeatureId, list[RelationshipRow]] = {}
    for r in effective:
        key = r.parent_feature_id if direction == "descendants" else r.child_feature_id
        adj.setdefault(key, []).append(r)

    out: list[RelationshipRow] = []
    visited: set[FeatureId] = {source}
    frontier: list[FeatureId] = [source]
    depth = 0
    while frontier:
        depth += 1
        if max_depth is not None and depth > max_depth:
            break
        next_frontier: list[FeatureId] = []
        for node in frontier:
            for edge in adj.get(node, []):
                neighbor = (
                    edge.child_feature_id
                    if direction == "descendants"
                    else edge.parent_feature_id
                )
                if neighbor in visited:
                    raise CycleDetectedError(
                        cycle_message, context={"feature_id": str(neighbor)}
                    )
                visited.add(neighbor)
                out.append(
                    RelationshipRow(
                        id=RelationshipId(uuid4()),
                        parent_feature_id=(
                            source if direction == "descendants" else neighbor
                        ),
                        child_feature_id=(
                            neighbor if direction == "descendants" else source
                        ),
                        relationship_kind=relationship_kind,
                        relationship_metric=None,
                        distance_m=None,
                        derived_from_ingestion_run_id=edge.derived_from_ingestion_run_id,
                        scenario_id=scenario_id,
                        is_removal=False,
                        metadata_json={},
                        valid_from=edge.valid_from,
                        valid_to=None,
                        is_current=True,
                        created_at=edge.created_at,
                    )
                )
                next_frontier.append(neighbor)
        frontier = next_frontier

    return out


__all__ = ["assert_acyclic_containment", "bfs_closure", "Direction"]
