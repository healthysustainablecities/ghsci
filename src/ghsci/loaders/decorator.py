"""``@source_loader`` decorator.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract": every
loader declares its identity and contract via the decorator; the
decorator validates the spec, registers the class in the global
``LoaderRegistry``, and stamps the spec onto the class as
``__loader_spec__`` for the DAG runner to consult later.

Decorator-time validation (per ``09_INDICATOR_LIFECYCLE.md``'s
"Validation surfaces" model, applied to loaders as well):

* ``provider``, ``integration_role`` non-empty.
* ``transformation_steps`` non-empty.
* ``standardized_contract`` ∈ {raster_v1, vector_v1, network_v1,
  tabular_v1, gtfs_v1}.
* ``upstream_loaders`` is a list of strings. Derived loaders may
  declare an empty list — that's the "root" derived loader pattern
  (e.g. ``RegionLoader``), which derives from project configuration
  with no upstream loader.
* ``produces_feature_types`` / ``produces_relationship_kinds`` /
  ``produces_observation_keys`` declare what the loader writes;
  used by the DAG runner for plan-time consistency checks.
* ``expectation_set`` must be a subclass of
  ``ghsci.loaders.types.ExpectationSet``.

Anything that fails decorator-time validation raises
``LoaderDefinitionError`` at import; the module fails to load.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ghsci.loaders.types import ExpectationSet

StandardizedContract = Literal[
    "raster_v1",
    "vector_v1",
    "network_v1",
    "tabular_v1",
    "gtfs_v1",
]
"""Per ``05_DATA_PIPELINE.md``: a Standardized asset must conform to
one of the typed contracts. Adding a new contract is additive (no DB
migration); removing one is a v2 break."""


class LoaderDefinitionError(ValueError):
    """Decorator-time validation failure on ``@source_loader``.

    Raised at import; the module fails to load. Equivalent to
    ``IndicatorDefinitionError`` in the indicator subsystem.
    """

    code = "loader_definition"


class LoaderSpec(BaseModel):
    """The loader's typed metadata, extracted by the decorator.

    Stamped onto the decorated class as ``__loader_spec__``. The
    catalog sync algorithm projects each spec into a
    ``catalog.data_source`` row when its source is first selected.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    integration_role: str
    transformation_steps: list[str]
    standardized_contract: StandardizedContract
    upstream_loaders: list[str] = []
    produces_feature_types: list[str] = []
    produces_relationship_kinds: list[str] = []
    produces_observation_keys: list[str] = []
    parameters_model: type[BaseModel] | None = None
    """Optional Pydantic model for typed loader parameters. The
    JSON Schema is generated from this and frozen on
    ``catalog.data_source.parameters_json`` at first apply."""
    expectation_set: type[ExpectationSet] | None = None
    """Validation suite class; sync evaluates against the
    Standardized asset before any Curated row is written."""

    impl_version: str = "1"
    """Implementation-semantics version of this loader's OUTPUT identity.

    Folded into the ingestion idempotency key (only when != "1", so every
    pre-existing key is untouched). Bump it when a code change alters what the
    loader emits for identical inputs — e.g. a walk-order change that re-keys
    ``source_record_ref`` — so the runner's no-op manifest reuse cannot
    rehydrate a stale generation. A bump re-keys exactly this loader once per
    project; the orphan sweep retires the prior generation on the next apply
    (docs/architecture/PERF_VECTORIZED_LOADERS_PLAN.md, decision D2)."""

    @field_validator("provider", "integration_role")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise LoaderDefinitionError(
                "provider and integration_role must be non-empty"
            )
        return value

    @field_validator("transformation_steps")
    @classmethod
    def _at_least_one_step(cls, value: list[str]) -> list[str]:
        if not value:
            raise LoaderDefinitionError(
                "transformation_steps must declare at least one step"
            )
        for step in value:
            if not step or not step.strip():
                raise LoaderDefinitionError(
                    "every transformation_step must be a non-empty string"
                )
        return value

    @model_validator(mode="after")
    def _provider_consistency(self) -> LoaderSpec:
        # External-fetch loaders must include the raw_fetch step per
        # the Loader contract section. Derived loaders may have empty
        # upstream_loaders — that's the "root" derived loader pattern
        # used by RegionLoader (reads project config; no external
        # fetch, no upstream loader).
        if self.provider != "derived" and "raw_fetch" not in self.transformation_steps:
            raise LoaderDefinitionError(
                "external-fetch loaders (provider != 'derived') must include "
                "'raw_fetch' in transformation_steps"
            )
        return self

    @field_validator("expectation_set")
    @classmethod
    def _expectation_set_subclass(
        cls, value: type[ExpectationSet] | None
    ) -> type[ExpectationSet] | None:
        if value is None:
            return None
        if not isinstance(value, type) or not issubclass(value, ExpectationSet):
            raise LoaderDefinitionError(
                "expectation_set must be a subclass of "
                "ghsci.loaders.types.ExpectationSet"
            )
        return value


def source_loader(
    *,
    provider: str,
    integration_role: str,
    transformation_steps: list[str],
    standardized_contract: StandardizedContract,
    upstream_loaders: list[str] | None = None,
    produces_feature_types: list[str] | None = None,
    produces_relationship_kinds: list[str] | None = None,
    produces_observation_keys: list[str] | None = None,
    parameters: type[BaseModel] | None = None,
    expectation_set: type[ExpectationSet] | None = None,
    impl_version: str = "1",
) -> Any:
    """Register a loader class.

    Stamps a ``LoaderSpec`` onto the decorated class as
    ``__loader_spec__``, registers it under
    ``(provider, integration_role)`` in the global ``LoaderRegistry``,
    and returns the class unchanged. The decorator validates the spec
    via Pydantic; failures raise ``LoaderDefinitionError`` at import.
    """
    # Pydantic wraps field-validator exceptions in ValidationError;
    # re-raise as LoaderDefinitionError so callers can catch the
    # decorator-time contract error specifically.
    from pydantic import ValidationError

    try:
        spec = LoaderSpec(
            provider=provider,
            integration_role=integration_role,
            transformation_steps=list(transformation_steps),
            standardized_contract=standardized_contract,
            upstream_loaders=list(upstream_loaders or []),
            produces_feature_types=list(produces_feature_types or []),
            produces_relationship_kinds=list(produces_relationship_kinds or []),
            produces_observation_keys=list(produces_observation_keys or []),
            parameters_model=parameters,
            expectation_set=expectation_set,
            impl_version=impl_version,
        )
    except ValidationError as exc:
        # The first error message carries the salient detail; re-
        # raise as the typed contract error.
        msg = "; ".join(err.get("msg", "invalid loader spec") for err in exc.errors())
        raise LoaderDefinitionError(msg) from exc

    def _decorate(cls: type) -> type:
        if not isinstance(cls, type):
            raise LoaderDefinitionError(
                f"@source_loader must decorate a class, not {type(cls).__name__}"
            )
        cls.__loader_spec__ = spec  # type: ignore[attr-defined]

        # Late import to avoid a module-level cycle (registry imports
        # decorator for type annotations only).
        from ghsci.loaders.registry import loader_registry

        loader_registry.register(cls)
        return cls

    return _decorate


__all__ = [
    "LoaderDefinitionError",
    "LoaderSpec",
    "StandardizedContract",
    "source_loader",
]
