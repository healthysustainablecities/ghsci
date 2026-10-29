"""Loader DAG topological resolver.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract": a
loader's ``upstream_loaders`` list names other loaders by their
``integration_role``; the DAG runner topologically sorts the chain
so each loader runs after its inputs are in Curated state.

Resolution policy when multiple providers fill the same role
(e.g. ``GHS-POP`` and ``user`` both fill ``population_raster``):
the caller picks the concrete provider via the project config
``SourceSelection``; this module's job is just to topo-order the
already-selected loaders.
"""

from __future__ import annotations

import graphlib
from collections.abc import Iterable

from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.registry import LoaderRegistry, LoaderRegistryError
from ghsci.storage.errors import CycleDetectedError


def topological_order(
    loaders: Iterable[type],
    *,
    registry: LoaderRegistry | None = None,
) -> list[type]:
    """Return ``loaders`` in topological order.

    Each loader is expected to carry an ``__loader_spec__`` (set by
    ``@source_loader``). Edges flow from ``upstream_loaders`` (by
    integration_role) → consumer. A cycle raises
    ``CycleDetectedError``; an unknown upstream role raises
    ``LoaderRegistryError`` (the runner never invokes a loader whose
    upstream is unresolved).

    The optional ``registry`` is consulted to resolve **required**
    upstream roles when they reference loaders not in the input set
    (e.g. the caller asks for ``[RasterGridLoader]`` but it depends on
    ``RegionLoader`` registered globally). Resolved upstreams are added
    to the output, so the returned list is the *closure* over the
    required upstream dependencies of the input set, in topological
    order. (The resolver owns which optional sources a project includes;
    a loader that doesn't need an upstream simply doesn't declare it.)
    """
    loaders = list(loaders)  # Iterable includes generators consumed only once.
    selected: dict[str, type] = {}  # integration_role → loader class
    for cls in loaders:
        spec = _spec_of(cls)
        if (
            spec.integration_role in selected
            and selected[spec.integration_role] is not cls
        ):
            raise LoaderRegistryError(
                f"multiple selected loaders fill role {spec.integration_role!r}"
            )
        selected[spec.integration_role] = cls

    # Walk the required-upstream closure.
    reg = registry
    pending: list[type] = list(loaders)
    while pending:
        cls = pending.pop()
        spec = _spec_of(cls)
        for up_role in spec.upstream_loaders:
            if up_role in selected:
                continue
            if reg is None:
                raise LoaderRegistryError(
                    f"loader {spec.integration_role!r} declares "
                    f"upstream_loaders={spec.upstream_loaders!r} but "
                    f"upstream {up_role!r} is not in the input set "
                    "and no registry was provided to resolve it",
                )
            siblings = reg.by_integration_role(up_role)
            if not siblings:
                raise LoaderRegistryError(
                    f"loader {spec.integration_role!r} declares upstream "
                    f"{up_role!r} but no loader is registered for that role",
                )
            if len(siblings) > 1:
                raise LoaderRegistryError(
                    f"loader {spec.integration_role!r} declares upstream "
                    f"{up_role!r} but multiple loaders fill that role: "
                    f"{[_spec_of(s).provider for s in siblings]} — caller "
                    "must select the concrete provider",
                )
            up_cls = siblings[0]
            selected[up_role] = up_cls
            pending.append(up_cls)

    # Topological sort over the required-upstream edges. ``graphlib`` owns the
    # predecessor-counting + cycle detection; we keep the deterministic
    # lexicographically-smallest tie-break among ready roles (``min`` each step,
    # input-order-independent — matches the resolver's expected chain order).
    # Every required upstream is in ``selected`` (the closure walk above
    # resolved it or raised), so every predecessor is a node.
    incoming: dict[str, set[str]] = {
        role: set(_spec_of(cls).upstream_loaders) for role, cls in selected.items()
    }
    sorter = graphlib.TopologicalSorter(incoming)
    try:
        sorter.prepare()
    except graphlib.CycleError as exc:
        # exc.args[1] is a list of nodes forming a cycle.
        cycle_members = sorted(set(exc.args[1]) & set(selected))
        raise CycleDetectedError(
            "loader DAG has a cycle",
            context={"cycle_members": cycle_members},
        ) from exc

    out_order: list[str] = []
    ready = set(sorter.get_ready())
    while ready:
        role = min(ready)
        out_order.append(role)
        ready.remove(role)
        sorter.done(role)
        ready.update(sorter.get_ready())

    return [selected[r] for r in out_order]


def _spec_of(cls: type) -> LoaderSpec:
    spec = getattr(cls, "__loader_spec__", None)
    if not isinstance(spec, LoaderSpec):
        raise LoaderRegistryError(
            f"{cls.__name__} has no __loader_spec__; use @source_loader",
        )
    return spec


__all__ = ["topological_order"]
