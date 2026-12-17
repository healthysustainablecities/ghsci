"""Tier 1 — ``@source_loader`` decorator-time validation.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract" + the
decorator's docstring. These tests run against the in-process
registry but use a fresh ``LoaderRegistry`` per test where they need
isolated state.
"""

from __future__ import annotations

import pytest

from ghsci.loaders import LoaderRegistry, source_loader
from ghsci.loaders.decorator import LoaderDefinitionError
from ghsci.loaders.registry import LoaderRegistryError


@pytest.mark.decorator
def test_source_loader_stamps_spec_on_class() -> None:
    @source_loader(
        provider="derived",
        integration_role="region",
        upstream_loaders=["upstream_x"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["region"],
    )
    class _Loader:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    spec = _Loader.__loader_spec__
    assert spec.provider == "derived"
    assert spec.integration_role == "region"
    assert spec.standardized_contract == "vector_v1"
    assert spec.upstream_loaders == ["upstream_x"]


class _External:
    def fetch_raw(self, ctx: object) -> object:
        raise NotImplementedError

    def standardize(self, ctx: object, raw: object) -> object:
        raise NotImplementedError

    def to_curated(
        self, ctx: object, standardized: object, upstreams: object
    ) -> object:
        raise NotImplementedError


@pytest.mark.decorator
@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"transformation_steps": ["standardize_to_cog"]}, "raw_fetch"),
        ({"standardized_contract": "not_a_contract"}, "raster_v1"),
        ({"expectation_set": object}, "ExpectationSet"),
    ],
)
def test_source_loader_rejects_an_invalid_declaration(
    declared: dict[str, object], message: str
) -> None:
    """Every external-fetch loader must declare a ``raw_fetch`` step
    (``05_DATA_PIPELINE.md``), a known contract and a real expectation set."""
    valid: dict[str, object] = {
        "provider": "GHS-POP",
        "integration_role": "population_raster",
        "transformation_steps": ["raw_fetch", "standardize"],
        "standardized_contract": "raster_v1",
    }
    with pytest.raises(LoaderDefinitionError, match=message):
        source_loader(**(valid | declared))(type("_Loader", (_External,), {}))  # type: ignore[arg-type]


@pytest.mark.decorator
def test_loader_registry_round_trip() -> None:
    """Isolated registry — manual register without going through the
    process-global @source_loader."""

    def declared(provider: str) -> type:
        return source_loader(
            provider=provider,
            integration_role="role_a",
            transformation_steps=["raw_fetch", "standardize"],
            standardized_contract="raster_v1",
        )(type("_Loader", (_External,), {}))

    ghs_pop, user = declared("GHS-POP"), declared("user")
    reg = LoaderRegistry()
    reg.register(ghs_pop)
    assert len(reg) == 1
    reg.register(user)
    assert reg.get(provider="GHS-POP", integration_role="role_a") is ghs_pop
    assert ("GHS-POP", "role_a") in reg
    assert set(reg.by_integration_role("role_a")) == {ghs_pop, user}


@pytest.mark.decorator
def test_loader_registry_rejects_duplicate() -> None:
    """Decorating two distinct classes for the same
    (provider, integration_role) raises at the second decoration —
    the @source_loader decorator's auto-registration is what
    catches it in production."""

    @source_loader(
        provider="derived",
        integration_role="role_b",
        upstream_loaders=["x"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class LoaderB1:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    with pytest.raises(LoaderRegistryError, match="already registered"):

        @source_loader(
            provider="derived",
            integration_role="role_b",
            upstream_loaders=["x"],
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        )
        class LoaderB2:
            def derive(self, ctx: object, upstreams: object) -> object:
                raise NotImplementedError

    # silence "unused class" lint
    _ = LoaderB1
