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
from ghsci.loaders.types import ExpectationSet


class _BareExpectations(ExpectationSet):
    pass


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


@pytest.mark.decorator
def test_source_loader_external_requires_raw_fetch() -> None:
    """Per ``05_DATA_PIPELINE.md`` "External-fetch loader": every
    external-fetch loader must declare a ``raw_fetch`` step."""
    with pytest.raises(LoaderDefinitionError, match="raw_fetch"):

        @source_loader(
            provider="GHS-POP",
            integration_role="population_raster",
            transformation_steps=["standardize_to_cog"],  # missing raw_fetch
            standardized_contract="raster_v1",
        )
        class _Loader:
            def fetch_raw(self, ctx: object) -> object:
                raise NotImplementedError

            def standardize(self, ctx: object, raw: object) -> object:
                raise NotImplementedError

            def to_curated(
                self, ctx: object, standardized: object, upstreams: object
            ) -> object:
                raise NotImplementedError


@pytest.mark.decorator
def test_source_loader_derived_allows_no_upstreams() -> None:
    """RegionLoader-style: derived loader that reads project config
    rather than another loader. ``upstream_loaders=[]`` is valid."""

    @source_loader(
        provider="derived",
        integration_role="region",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _Loader:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    assert _Loader.__loader_spec__.upstream_loaders == []


@pytest.mark.decorator
def test_source_loader_rejects_invalid_contract() -> None:
    with pytest.raises(LoaderDefinitionError):

        @source_loader(
            provider="x",
            integration_role="y",
            transformation_steps=["raw_fetch", "standardize"],
            standardized_contract="not_a_contract",  # type: ignore[arg-type]
        )
        class _Loader:
            def fetch_raw(self, ctx: object) -> object:
                raise NotImplementedError

            def standardize(self, ctx: object, raw: object) -> object:
                raise NotImplementedError

            def to_curated(
                self, ctx: object, standardized: object, upstreams: object
            ) -> object:
                raise NotImplementedError


@pytest.mark.decorator
def test_source_loader_expectation_set_must_subclass() -> None:
    class _NotAnExpectationSet:
        pass

    with pytest.raises(LoaderDefinitionError, match="ExpectationSet"):

        @source_loader(
            provider="x",
            integration_role="y",
            transformation_steps=["raw_fetch", "standardize"],
            standardized_contract="vector_v1",
            expectation_set=_NotAnExpectationSet,  # type: ignore[arg-type]
        )
        class _Loader:
            def fetch_raw(self, ctx: object) -> object:
                raise NotImplementedError

            def standardize(self, ctx: object, raw: object) -> object:
                raise NotImplementedError

            def to_curated(
                self, ctx: object, standardized: object, upstreams: object
            ) -> object:
                raise NotImplementedError


@pytest.mark.decorator
def test_loader_registry_round_trip() -> None:
    """Isolated registry — manual register without going through the
    process-global @source_loader."""

    @source_loader(
        provider="derived",
        integration_role="role_a",
        upstream_loaders=["x"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class LoaderA:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    reg = LoaderRegistry()
    reg.register(LoaderA)
    assert reg.get(provider="derived", integration_role="role_a") is LoaderA
    assert ("derived", "role_a") in reg
    assert len(reg) == 1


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


@pytest.mark.decorator
def test_loader_registry_by_integration_role() -> None:
    @source_loader(
        provider="GHS-POP",
        integration_role="population_raster",
        transformation_steps=["raw_fetch", "standardize"],
        standardized_contract="raster_v1",
    )
    class GhsPop:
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
    class UserRaster:
        def fetch_raw(self, ctx: object) -> object:
            raise NotImplementedError

        def standardize(self, ctx: object, raw: object) -> object:
            raise NotImplementedError

        def to_curated(
            self, ctx: object, standardized: object, upstreams: object
        ) -> object:
            raise NotImplementedError

    reg = LoaderRegistry()
    reg.register(GhsPop)
    reg.register(UserRaster)
    siblings = reg.by_integration_role("population_raster")
    assert {cls.__name__ for cls in siblings} == {"GhsPop", "UserRaster"}
