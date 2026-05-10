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

    The optional ``registry`` is consulted to resolve upstream roles
    when they reference loaders not in the input set (e.g. the caller
    asks for ``[RasterGridLoader]`` but it depends on ``RegionLoader``
    + ``GridLoader`` registered globally). Resolved upstreams are
    added to the output, so the returned list is the *closure* over
    upstream dependencies of the input set, in topological order.
    """
    selected: dict[str, type] = {}  # integration_role → loader class
    for cls in loaders:
        spec = _spec_of(cls)
        selected[spec.integration_role] = cls

    # Walk upstream closure.
    reg = registry
    pending: list[type] = list(loaders)
    while pending:
        cls = pending.pop()
        spec = _spec_of(cls)
        # Required + optional upstreams walk the same closure, but
        # optional ones are silently skipped when no loader is
        # registered for the role (e.g. a project without GTFS).
        optional_ups = set(spec.optional_upstream_loaders)
        for up_role in (*spec.upstream_loaders, *spec.optional_upstream_loaders):
            if up_role in selected:
                continue
            if reg is None:
                # Optional upstreams without a registry are silently
                # dropped — same behavior as the "registered but no
                # producer" branch below; otherwise registry-less
                # callers (tests) couldn't use optional upstreams at all.
                if up_role in optional_ups:
                    continue
                raise LoaderRegistryError(
                    f"loader {spec.integration_role!r} declares "
                    f"upstream_loaders={spec.upstream_loaders!r} but "
                    f"upstream {up_role!r} is not in the input set "
                    "and no registry was provided to resolve it",
                )
            siblings = reg.by_integration_role(up_role)
            if not siblings:
                if up_role in optional_ups:
                    continue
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

    # Kahn's algorithm.
    incoming: dict[str, set[str]] = {
        role: set(_spec_of(cls).upstream_loaders)
        | set(_spec_of(cls).optional_upstream_loaders)
        for role, cls in selected.items()
    }
    # Restrict edges to the selected set; a missing upstream means we
    # already raised above.
    for role, ups in incoming.items():
        incoming[role] = {u for u in ups if u in selected}

    ready: list[str] = sorted([r for r, ups in incoming.items() if not ups])
    out_order: list[str] = []
    while ready:
        role = ready.pop(0)
        out_order.append(role)
        for downstream, ups in incoming.items():
            if role in ups:
                ups.remove(role)
                if not ups and downstream not in out_order and downstream not in ready:
                    ready.append(downstream)
        ready.sort()  # stable per-step alphabetical to keep order deterministic

    if len(out_order) != len(selected):
        leftover = set(selected) - set(out_order)
        raise CycleDetectedError(
            "loader DAG has a cycle",
            context={"cycle_members": sorted(leftover)},
        )

    return [selected[r] for r in out_order]


def _spec_of(cls: type) -> LoaderSpec:
    spec = getattr(cls, "__loader_spec__", None)
    if not isinstance(spec, LoaderSpec):
        raise LoaderRegistryError(
            f"{cls.__name__} has no __loader_spec__; use @source_loader",
        )
    return spec


__all__ = ["topological_order"]
