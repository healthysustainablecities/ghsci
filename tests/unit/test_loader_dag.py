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
        pass

    _L.__name__ = f"L_{role}"
    return _L


@pytest.mark.unit
def test_topological_order_chain() -> None:
    region = _derived("region", [])
    grid = _derived("grid_cells", ["region"])
    samples = _derived("sample_points", ["region", "grid_cells"])
    ordered = topological_order([region, grid, samples])
    role_order = [c.__loader_spec__.integration_role for c in ordered]
    assert role_order == ["region", "grid_cells", "sample_points"]


@pytest.mark.unit
def test_topological_order_input_order_independent() -> None:
    region = _derived("region", [])
    grid = _derived("grid_cells", ["region"])
    ordered = topological_order([grid, region])
    roles = [c.__loader_spec__.integration_role for c in ordered]
    assert roles == ["region", "grid_cells"]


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
    """With a registry but no provider for the role, raises."""
    from ghsci.loaders import loader_registry

    grid = _derived("grid_cells", ["nonexistent_role"])
    with pytest.raises(LoaderRegistryError, match="no loader is registered"):
        topological_order([grid], registry=loader_registry)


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
        pass

    @source_loader(
        provider="user",
        integration_role="population_raster",
        transformation_steps=["raw_fetch", "standardize"],
        standardized_contract="raster_v1",
    )
    class _Custom:
        pass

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


@pytest.mark.unit
def test_topological_order_isolated_registry() -> None:
    """LoaderRegistry can be constructed in isolation and resolved
    against — supports tests that don't want process-global state."""
    reg = LoaderRegistry()

    @source_loader(
        provider="derived",
        integration_role="iso_a",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _A:
        pass

    @source_loader(
        provider="derived",
        integration_role="iso_b",
        upstream_loaders=["iso_a"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _B:
        pass

    # The decorator already wrote into the global registry; transplant
    # to the isolated one.
    from ghsci.loaders import loader_registry

    reg.register(loader_registry.get(provider="derived", integration_role="iso_a"))
    reg.register(loader_registry.get(provider="derived", integration_role="iso_b"))

    ordered = topological_order([_B], registry=reg)
    assert [c.__loader_spec__.integration_role for c in ordered] == [
        "iso_a",
        "iso_b",
    ]


def _derived_with_optional(role: str, required: list[str], optional: list[str]) -> type:
    @source_loader(
        provider="derived",
        integration_role=role,
        upstream_loaders=required,
        optional_upstream_loaders=optional,
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _L:
        pass

    _L.__name__ = f"L_{role}"
    return _L


@pytest.mark.unit
def test_optional_upstream_silently_skipped_when_not_registered() -> None:
    """An optional upstream with no registered producer is dropped
    from the closure — no error raised. Mirrors the v2 'project
    without GTFS' case for AccessibilityLoader."""
    region = _derived("region", [])
    consumer = _derived_with_optional("acc", ["region"], ["gtfs"])
    reg = LoaderRegistry()
    reg.register(region)
    reg.register(consumer)
    ordered = topological_order([consumer], registry=reg)
    roles = [c.__loader_spec__.integration_role for c in ordered]
    assert roles == ["region", "acc"]
    assert "gtfs" not in roles


@pytest.mark.unit
def test_optional_upstream_skipped_without_registry() -> None:
    """The reg=None path also tolerates absent optional upstreams.
    Without this, registry-less callers (unit tests, ad-hoc planners)
    couldn't construct chains that declare optional upstream roles."""
    consumer = _derived_with_optional("acc", [], ["gtfs"])
    ordered = topological_order([consumer])
    assert [c.__loader_spec__.integration_role for c in ordered] == ["acc"]


@pytest.mark.unit
def test_optional_upstream_not_pulled_from_registry_when_absent_from_input() -> None:
    """An optional upstream is NEVER auto-pulled from the registry, even
    when a producer IS registered. "Optional" means the caller decides
    whether to include it — registry presence must not force it in.

    This is the GTFS-less-project invariant: ``GtfsLoader`` is a
    registered builtin, but a project whose ``sources.gtfs`` is empty
    leaves it out of the input set and must NOT get a ``gtfs`` task in
    its DAG. Auto-pulling it (the prior behaviour) scheduled a ``gtfs``
    loader the runner then failed for lack of a registered ``gtfs``
    data_source, hard-failing the whole apply."""
    region = _derived("region", [])
    gtfs = _derived("gtfs", ["region"])  # registered, but NOT in input set
    consumer = _derived_with_optional("acc", ["region"], ["gtfs"])
    reg = LoaderRegistry()
    for c in (region, gtfs, consumer):
        reg.register(c)
    ordered = topological_order([consumer], registry=reg)
    roles = [c.__loader_spec__.integration_role for c in ordered]
    assert roles == ["region", "acc"]
    assert "gtfs" not in roles


@pytest.mark.unit
def test_optional_upstream_ordered_ahead_when_in_input_set() -> None:
    """When the caller DOES include the optional upstream in the input
    set (a project WITH GTFS), the optional edge is honored and the
    upstream is ordered ahead of its consumer — same as a required
    upstream."""
    region = _derived("region", [])
    gtfs = _derived("gtfs", ["region"])
    consumer = _derived_with_optional("acc", ["region"], ["gtfs"])
    reg = LoaderRegistry()
    for c in (region, gtfs, consumer):
        reg.register(c)
    # Caller includes gtfs explicitly (the resolver does this when
    # ``sources.gtfs`` is configured).
    ordered = topological_order([region, gtfs, consumer], registry=reg)
    roles = [c.__loader_spec__.integration_role for c in ordered]
    assert roles == ["region", "gtfs", "acc"]


@pytest.mark.unit
def test_required_upstream_still_raises_when_absent() -> None:
    """The required/optional distinction matters — moving a role to
    optional must not weaken the required-upstream guarantee."""
    consumer = _derived_with_optional("acc", ["network"], ["gtfs"])
    reg = LoaderRegistry()
    reg.register(consumer)  # no network producer
    with pytest.raises(LoaderRegistryError, match="network"):
        topological_order([consumer], registry=reg)
