"""``@indicator`` decorator.

Per ``docs/architecture/08_INDICATOR_AUTHORING.md`` "Decorator
signature (target shape)" and ``09_INDICATOR_LIFECYCLE.md``
"Validation surfaces" — surface 1 (decorator-time): rejects type
errors on decorator arguments, ``slug`` invariants, ``value_type``
membership, ``inputs`` shape. Equivalent to ``LoaderDefinitionError``
in the loader subsystem.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
    InputBase,
    ObservationInput,
)
from ghsci.storage.interfaces.indicator_catalog import (
    AggregationMethod,
    ComputationKind,
    IndicatorStatus,
)
from ghsci.storage.interfaces.observation import ValueType

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class IndicatorDefinitionError(ValueError):
    """Decorator-time validation failure on ``@indicator``.

    Raised at import; the module fails to load. Surfaces 2 (sync-
    time), 3 (plan-time), and 4 (run-time) have their own error
    types per ``09_INDICATOR_LIFECYCLE.md``.
    """

    code = "indicator_definition"


class IndicatorSpec(BaseModel):
    """The indicator's typed metadata, extracted by the decorator.

    An indicator is a named, documented summary measure of a health- or
    sustainability-relevant aspect of a city, computed by a stated method from data for a
    reporting unit (a sample point, grid cell, area or the region) and expressed so values
    compare across units and cities (a rate, share, density, distance, weighted mean or
    score). A published sub-index of a composite is an indicator. A value used only as an
    input, a denominator or a study-region fact is data or context, even when stored per
    grid cell: it is not listed as an indicator, and where it has a map form it is a map
    layer.

    The known exceptions are listed in ``docs/architecture/08_INDICATOR_AUTHORING.md``.

    Stamped onto the kernel function as ``__indicator_spec__``. The
    catalog sync algorithm projects each spec into a
    ``curated.indicator_definition`` row.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Identity
    slug: str
    name: str
    description: str | None = None
    category: Topic | None = None
    """The indicator's topic (``_metric_labels.Topic``): the one grouping every
    view uses. A published metric's topic is its publication owner's category."""
    metric_family: str | None = None
    """Optional explicit metric-family id, grouping this slug with its
    other-grain siblings when there is NO aggregate edge to derive the grouping
    from — e.g. population density (a direct ``grid_cell`` indicator plus a direct
    ``region`` indicator that is *not* a rollup of it). Rollup chains derive their
    family from the aggregate edges (``IndicatorResultInput(grouped_by=…)``) and
    leave this ``None``. Consumed by the metric-family projection backing ``GET
    /catalog/metrics``; deliberately NOT written to the catalog manifest."""
    output_of: str | None = None
    """The slug this one is another reading of: the same definition aggregated or
    normalised another way (a simple average beside the per-person figure, per km²
    beside a count, a custom area beside the city). It stays its own metric, and a
    reader still counts one indicator (``metrics.indicator_outputs``). ``None`` for
    a different quantity, even one computed from this slug: a threshold score reads
    a distance, a z-score reads a local value. Not written to the manifest either."""
    version: str = "1"
    publication: MetricLabel | None = None
    """Editorial metadata, declared once per published metric family."""
    default_display: Literal["shown", "hidden"] = "shown"
    """Whether Analysis lists the published metric unless a project chooses
    otherwise (``indicators.display``). Set on the publication owner only; a
    hidden metric is still computed and downloadable."""
    scientific_resources: tuple[str, ...] = ()
    """Bundled scientific inputs as ``package:relative/path``; bytes enter reuse identity."""
    result_storage: Literal["persisted", "intermediate"] = "persisted"
    status: IndicatorStatus = "active"

    # Computation
    computation_kind: ComputationKind
    implementation_ref: str
    """Dotted path ``module:fn`` so the worker can resolve the kernel
    without re-importing the whole registry."""

    # Result shape
    result_grain: str
    applies_to: list[str] = []
    value_type: ValueType
    unit: str | None = None
    valid_min: float | None = None
    valid_max: float | None = None
    #: How this slug's values aggregate into ANY coarser view — overview tile
    #: blocks and region rollups alike. ``weighted_mean`` = weight by resident
    #: population (the map reads exactly this; see ``block_rule``). ``None``/``mean`` = plain member average.
    aggregation_method: AggregationMethod | None = None

    # Typed surfaces
    inputs: dict[str, InputBase]
    parameters_model: type[BaseModel] | None = None
    """Optional Pydantic model carrying the indicator's parameter
    schema. The decorator generates the JSON Schema from this model;
    catalog sync writes it to
    ``curated.indicator_definition.parameters_json``."""
    materializations: list[Literal["geojson", "mvt", "cog", "geoparquet", "csv"]] = []

    @field_validator("scientific_resources")
    @classmethod
    def _resource_identifiers(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            package, separator, name = value.partition(":")
            if (
                not separator
                or not package
                or not name
                or name.startswith("/")
                or "\\" in name
                or any(p in {"", ".", ".."} for p in name.split("/"))
            ):
                raise IndicatorDefinitionError(
                    "scientific_resources requires package:relative/path identifiers"
                )
        return values

    @model_validator(mode="after")
    def _publication_has_topic(self) -> IndicatorSpec:
        if self.publication is not None and self.category is None:
            raise IndicatorDefinitionError(
                f"{self.slug}: a publication needs a category, its topic"
            )
        if self.default_display != "shown" and self.publication is None:
            raise IndicatorDefinitionError(
                f"{self.slug}: default_display needs a publication"
            )
        return self

    @model_validator(mode="after")
    def _supported_execution_contract(self) -> IndicatorSpec:
        for alias, inp in self.inputs.items():
            if inp.filters:
                raise IndicatorDefinitionError(
                    f"input {alias!r}: filters are not implemented"
                )
            if inp.cardinality != "many":
                raise IndicatorDefinitionError(
                    f"input {alias!r}: cardinality='one' is not implemented"
                )
        if self.result_storage == "intermediate" and self.value_type not in {
            "numeric",
            "integer",
        }:
            raise IndicatorDefinitionError(
                "result_storage='intermediate' requires numeric/integer values"
            )
        return self

    @field_validator("slug")
    @classmethod
    def _slug_format(cls, value: str) -> str:
        if not value:
            raise IndicatorDefinitionError("slug must be non-empty")
        if not _SLUG_RE.match(value):
            raise IndicatorDefinitionError(
                f"slug must be snake_case (lowercase letters, digits, "
                f"underscores; first char a letter); got {value!r}"
            )
        return value

    @field_validator("name", "implementation_ref", "result_grain")
    @classmethod
    def _required_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise IndicatorDefinitionError(
                "name, implementation_ref, and result_grain must be non-empty"
            )
        return value

    @field_validator("inputs")
    @classmethod
    def _inputs_non_empty(cls, value: dict[str, InputBase]) -> dict[str, InputBase]:
        if not value:
            raise IndicatorDefinitionError("inputs must declare at least one input")
        for alias in value.keys():
            if not _SLUG_RE.match(alias):
                raise IndicatorDefinitionError(
                    f"input alias must be snake_case; got {alias!r}"
                )
        return value

    @model_validator(mode="after")
    def _computation_kind_consistency(self) -> IndicatorSpec:
        """Per ``09_INDICATOR_LIFECYCLE.md`` "computation_kind
        consistency rules". Decorator catches the obvious violations;
        sync-time validation re-checks against catalog state."""
        has_indicator_input = any(
            isinstance(v, IndicatorResultInput) for v in self.inputs.values()
        )
        if self.computation_kind == "direct" and has_indicator_input:
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}: computation_kind='direct' forbids "
                "IndicatorResultInput; use 'composite' for chained metrics"
            )
        if self.computation_kind == "derived" and has_indicator_input:
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}: computation_kind='derived' forbids "
                "IndicatorResultInput; use 'composite' for chained metrics"
            )
        if self.computation_kind == "composite" and not has_indicator_input:
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}: computation_kind='composite' requires "
                "at least one IndicatorResultInput"
            )
        return self

    @model_validator(mode="after")
    def _weighted_mean_weight_input_contract(self) -> IndicatorSpec:
        """A ``weighted_mean`` IndicatorResultInput must name a sibling
        ObservationInput as its weight. Caught at decorator time so a bad
        wiring fails at import rather than at compute (per the ``weight_input``
        contract in ``idl.IndicatorResultInput``)."""
        for alias, inp in self.inputs.items():
            if not isinstance(inp, IndicatorResultInput):
                continue
            if inp.aggregation != "weighted_mean":
                continue
            weight_alias = inp.weight_input
            if not weight_alias:
                raise IndicatorDefinitionError(
                    f"slug={self.slug!r}, input {alias!r}: "
                    "aggregation='weighted_mean' requires weight_input naming a "
                    "sibling ObservationInput"
                )
            if weight_alias == alias:
                raise IndicatorDefinitionError(
                    f"slug={self.slug!r}, input {alias!r}: weight_input must not "
                    "reference itself"
                )
            sibling = self.inputs.get(weight_alias)
            if sibling is None:
                raise IndicatorDefinitionError(
                    f"slug={self.slug!r}, input {alias!r}: "
                    f"weight_input={weight_alias!r} is not a declared input alias"
                )
            if not isinstance(sibling, ObservationInput):
                raise IndicatorDefinitionError(
                    f"slug={self.slug!r}, input {alias!r}: "
                    f"weight_input={weight_alias!r} must be an ObservationInput, "
                    f"got {type(sibling).__name__}"
                )
            if sibling.feature_type_slug is None:
                raise IndicatorDefinitionError(
                    f"slug={self.slug!r}, input {alias!r}: "
                    f"weight_input={weight_alias!r} must declare "
                    "feature_type_slug (the weighted-mean join needs the weight "
                    "observations' feature type)"
                )
            self._validate_weight_multiplier(alias, inp, sibling)
        return self

    def _validate_weight_multiplier(
        self,
        alias: str,
        inp: IndicatorResultInput,
        weight: ObservationInput,
    ) -> None:
        """A ``weight_multiplier_input`` must name a sibling ``FeatureAttributeInput``
        on the *same* feature type as the weight it scales.

        The feature-type check is the one that matters: the aggregation joins the
        multiplier to the weighted child by feature id, so a multiplier declared on a
        different feature type would silently match nothing and every weight would
        come back missing. Failing at import beats failing per-region at compute."""
        multiplier_alias = inp.weight_multiplier_input
        if multiplier_alias is None:
            return
        if multiplier_alias == alias:
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}, input {alias!r}: weight_multiplier_input must "
                "not reference itself"
            )
        multiplier = self.inputs.get(multiplier_alias)
        if multiplier is None:
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}, input {alias!r}: "
                f"weight_multiplier_input={multiplier_alias!r} is not a declared "
                "input alias"
            )
        if not isinstance(multiplier, FeatureAttributeInput):
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}, input {alias!r}: "
                f"weight_multiplier_input={multiplier_alias!r} must be a "
                f"FeatureAttributeInput, got {type(multiplier).__name__}"
            )
        if multiplier.feature_type_slug != weight.feature_type_slug:
            raise IndicatorDefinitionError(
                f"slug={self.slug!r}, input {alias!r}: "
                f"weight_multiplier_input={multiplier_alias!r} is declared on "
                f"feature_type_slug={multiplier.feature_type_slug!r} but the weight "
                f"input {inp.weight_input!r} is on "
                f"{weight.feature_type_slug!r}. The multiplier is joined to the "
                "weighted child by feature id, so the two must be the same feature "
                "type or every weight would resolve to nothing."
            )


KernelOutput = Iterable[IndicatorResultRow] | IndicatorResultBatch
KernelFn = Callable[[IndicatorContext, Any, Any], KernelOutput]
"""Type alias for the kernel signature the worker invokes."""


def indicator(
    *,
    slug: str,
    name: str,
    computation_kind: ComputationKind,
    result_grain: str,
    value_type: ValueType,
    inputs: dict[str, InputBase],
    description: str | None = None,
    category: Topic | None = None,
    metric_family: str | None = None,
    output_of: str | None = None,
    publication: MetricLabel | None = None,
    default_display: Literal["shown", "hidden"] = "shown",
    scientific_resources: tuple[str, ...] = (),
    result_storage: Literal["persisted", "intermediate"] = "persisted",
    version: str = "1",
    status: IndicatorStatus = "active",
    applies_to: list[str] | None = None,
    unit: str | None = None,
    valid_min: float | None = None,
    valid_max: float | None = None,
    aggregation_method: AggregationMethod | None = None,
    parameters: type[BaseModel] | None = None,
    materializations: list[Literal["geojson", "mvt", "cog", "geoparquet", "csv"]]
    | None = None,
) -> Callable[[KernelFn], KernelFn]:
    """Register an indicator kernel.

    Stamps an ``IndicatorSpec`` onto the decorated function as
    ``__indicator_spec__``, registers it under ``slug`` in the global
    ``IndicatorRegistry``, and returns the function unchanged. The
    decorator validates the spec via Pydantic; failures raise
    ``IndicatorDefinitionError`` at import.
    """

    def _decorate(fn: KernelFn) -> KernelFn:
        if not callable(fn):
            raise IndicatorDefinitionError(
                "@indicator must decorate a callable (the kernel function)"
            )

        impl_ref = f"{fn.__module__}:{fn.__qualname__}"

        # Pydantic wraps field-validator exceptions; re-raise typed.
        from pydantic import ValidationError

        try:
            spec = IndicatorSpec(
                slug=slug,
                name=name,
                description=description,
                category=category,
                metric_family=metric_family,
                output_of=output_of,
                publication=publication,
                default_display=default_display,
                scientific_resources=scientific_resources,
                result_storage=result_storage,
                version=version,
                status=status,
                computation_kind=computation_kind,
                implementation_ref=impl_ref,
                result_grain=result_grain,
                applies_to=list(applies_to or []),
                value_type=value_type,
                unit=unit,
                valid_min=valid_min,
                valid_max=valid_max,
                aggregation_method=aggregation_method,
                inputs=inputs,
                parameters_model=parameters,
                materializations=list(materializations or []),
            )
        except ValidationError as exc:
            msg = "; ".join(
                err.get("msg", "invalid indicator spec") for err in exc.errors()
            )
            raise IndicatorDefinitionError(msg) from exc

        fn.__indicator_spec__ = spec  # type: ignore[attr-defined]

        # Late import to avoid module cycles.
        from ghsci.indicators.registry import indicator_registry

        indicator_registry.register(fn)
        return fn

    return _decorate


__all__ = [
    "IndicatorDefinitionError",
    "IndicatorSpec",
    "KernelFn",
    "KernelOutput",
    "indicator",
]
