"""Cycle prevention for transitive containment relationships.

The materialized ``feature_relationship_closure`` table was removed (it had
zero production readers and was the riskiest, most-duplicated code in the
storage layer — see ``docs/ARCH_REMEDIATION_PLAN_2026-06-14.md`` P1-03').
Transitive descendants are recomputed on read by a recursive CTE over the
base ``feature_relationship`` edges in each adapter, and cycle prevention on
write walks the same base edges with :func:`assert_acyclic_containment` — a
pure, storage-agnostic walk-up over the one-parent-per-child containment
forest, used by both write paths.

Containment hierarchies are shallow (region → grid_cell → sample_point,
depth ≤ 2 per ``06_CANONICAL_DATA_MODEL.md``) and single-city scale, so the
walk is sub-millisecond.
"""

from __future__ import annotations

from ghsci.storage.errors import CycleDetectedError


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


__all__ = ["assert_acyclic_containment"]
