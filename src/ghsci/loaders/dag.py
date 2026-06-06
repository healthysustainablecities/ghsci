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

    The optional ``registry`` is consulted to resolve **required**
    upstream roles when they reference loaders not in the input set
    (e.g. the caller asks for ``[RasterGridLoader]`` but it depends on
    ``RegionLoader`` registered globally). Resolved upstreams are added
    to the output, so the returned list is the *closure* over the
    **required** upstream dependencies of the input set, in topological
    order.

    **Optional upstreams are NEVER auto-pulled from the registry.** An
    optional upstream is honored purely as an ordering edge, and only
    when the caller already included the producing loader in the input
    set. "Optional" means the consumer can run without it and the
    *caller* (the resolver) owns the decision of whether the project
    configured that source. The global builtin registry always carries
    every builtin loader, so resolving optionals from it would re-add
    loaders the caller deliberately excluded: a GTFS-less project leaves
    ``GtfsLoader`` out of ``loaders``, but ``AccessibilityLoader``
    declares ``gtfs`` as an optional upstream — pulling it back in from
    the registry would schedule a ``gtfs`` task the runner then fails
    (no registered ``gtfs`` data_source), hard-failing the whole apply.
    """
    selected: dict[str, type] = {}  # integration_role → loader class
    for cls in loaders:
        spec = _spec_of(cls)
        selected[spec.integration_role] = cls

    # Walk the REQUIRED-upstream closure. Optional upstreams are not
    # walked here — they're honored only as edges below, and only when
    # the producing loader is already in the input set (see docstring).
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

    # Kahn's algorithm.
    incoming: dict[str, set[str]] = {
        role: set(_spec_of(cls).upstream_loaders)
        | set(_spec_of(cls).optional_upstream_loaders)
        for role, cls in selected.items()
    }
    # Restrict edges to the selected set. A required upstream not in
    # ``selected`` is impossible (we raised above); an OPTIONAL upstream
    # not in ``selected`` is the normal "caller didn't include it" case
    # (e.g. GTFS-less project) — its edge is simply dropped, so the
    # consumer orders as if the optional producer doesn't exist.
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
