"""Tier 2 — LoaderDAG topological ordering + cycle detection."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from ghsci.loaders import LoaderRegistry, source_loader, topological_order
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.storage.errors import CycleDetectedError


@pytest.fixture(autouse=True)
def _isolate_loaders() -> Iterator[None]:
    """Each test gets a clean process-global loader registry; restore
    after."""
    from ghsci.loaders import loader_registry

    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    yield
    loader_registry._loaders.clear()  # noqa: SLF001
    loader_registry._loaders.update(saved)  # noqa: SLF001


def _derived(role: str, upstreams: list[str]) -> type:
    @source_loader(
        provider="derived",
        integration_role=role,
        upstream_loaders=upstreams,
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _L:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    _L.__name__ = f"L_{role}"
    return _L


@pytest.mark.unit
def test_topological_order_diamond() -> None:
    """A -> {B, C} -> D. B and C unlock together; the lexicographically-
    smallest-ready tie-break orders them deterministically (B before C),
    independent of input order."""
    a = _derived("a", [])
    b = _derived("b", ["a"])
    c = _derived("c", ["a"])
    d = _derived("d", ["b", "c"])
    ordered = topological_order([d, c, b, a])  # scrambled input
    roles = [cls.__loader_spec__.integration_role for cls in ordered]
    assert roles == ["a", "b", "c", "d"]


@pytest.mark.unit
def test_topological_order_reorders_newly_ready_lexicographically() -> None:
    """Multi-level: processing ``a_root`` unlocks ``m_mid`` (m < z), which must
    come BEFORE the already-ready ``z_root`` — the smallest-ready role is
    re-evaluated every step (NOT fixed insertion order). This is the case
    where a naive ``graphlib.static_order`` would diverge from the
    deterministic lexicographic chain order the resolver depends on."""
    a_root = _derived("a_root", [])
    z_root = _derived("z_root", [])
    m_mid = _derived("m_mid", ["a_root"])
    sink = _derived("sink", ["m_mid", "z_root"])
    ordered = topological_order([sink, z_root, m_mid, a_root])
    roles = [cls.__loader_spec__.integration_role for cls in ordered]
    assert roles == ["a_root", "m_mid", "z_root", "sink"]


@pytest.mark.unit
def test_topological_order_resolves_upstream_via_registry() -> None:
    """If a loader's upstream isn't in the input set, the registry
    pulls it in transitively."""
    from ghsci.loaders import loader_registry

    region = _derived("region", [])
    grid = _derived("grid_cells", ["region"])  # registers in global
    _ = region, grid  # silence "unused"

    # Caller asks only for grid; runner closure must include region.
    ordered = topological_order([grid], registry=loader_registry)
    roles = [c.__loader_spec__.integration_role for c in ordered]
    assert roles == ["region", "grid_cells"]


@pytest.mark.unit
def test_topological_order_unknown_upstream_without_registry() -> None:
    """Without a registry, an unknown upstream raises."""
    grid = _derived("grid_cells", ["region"])
    with pytest.raises(LoaderRegistryError, match="not in the input set"):
        topological_order([grid])


@pytest.mark.unit
def test_topological_order_unknown_upstream_with_registry() -> None:
    """With a registry that has no provider for the role, raises: it is the
    registry passed in that is consulted, not the process-global one."""
    _derived("region", [])  # registered globally, not in the one passed in
    grid = _derived("grid_cells", ["region"])
    with pytest.raises(LoaderRegistryError, match="no loader is registered"):
        topological_order([grid], registry=LoaderRegistry())


@pytest.mark.unit
def test_topological_order_ambiguous_upstream() -> None:
    """If two providers fill the same upstream role, caller must
    pick — raises rather than guessing."""
    from ghsci.loaders import loader_registry

    @source_loader(
        provider="GHS-POP",
        integration_role="population_raster",
        transformation_steps=["raw_fetch", "standardize"],
        standardized_contract="raster_v1",
    )
    class _Ghs:
        def fetch_raw(self, ctx: object) -> object:
            raise NotImplementedError

        def standardize(self, ctx: object, raw: object) -> object:
            raise NotImplementedError

        def to_curated(
            self, ctx: object, standardized: object, upstreams: object
        ) -> object:
            raise NotImplementedError

    @source_loader(
        provider="user",
        integration_role="population_raster",
        transformation_steps=["raw_fetch", "standardize"],
        standardized_contract="raster_v1",
    )
    class _Custom:
        def fetch_raw(self, ctx: object) -> object:
            raise NotImplementedError

        def standardize(self, ctx: object, raw: object) -> object:
            raise NotImplementedError

        def to_curated(
            self, ctx: object, standardized: object, upstreams: object
        ) -> object:
            raise NotImplementedError

    _ = _Ghs, _Custom

    consumer = _derived("pop_obs", ["population_raster"])
    with pytest.raises(LoaderRegistryError, match="multiple loaders"):
        topological_order([consumer], registry=loader_registry)


@pytest.mark.unit
def test_topological_order_detects_cycle() -> None:
    """Two derived loaders that depend on each other form a cycle."""
    a = _derived("a_role", ["b_role"])
    b = _derived("b_role", ["a_role"])
    with pytest.raises(CycleDetectedError):
        topological_order([a, b])
