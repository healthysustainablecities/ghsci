"""Indicator subsystem.

Per ``docs/architecture/07_INDICATOR_ARCHITECTURE.md`` (hub) and
``08_INDICATOR_AUTHORING.md`` (contributor surface): an indicator is
one Python module with one ``@indicator``-decorated function. The
decorator captures typed metadata (slug, computation_kind, inputs,
parameters, result shape); the registry holds every registered
indicator; catalog sync (``IndicatorCatalogRepository.sync``)
projects the registry into ``curated.indicator_definition`` /
``_input`` / ``_dependency`` rows.

M5 slice 1 ships the decorator + registry + IDL types. The planner +
worker (per ``10_INDICATOR_EXECUTION.md``) and concrete kernels land
in subsequent slices.
"""

from ghsci.indicators.decorator import (
    IndicatorDefinitionError,
    IndicatorSpec,
    indicator,
)
from ghsci.indicators.idl import (
    AssetInput,
    FeatureInput,
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    InputBase,
    ObservationInput,
    ParameterInput,
)
from ghsci.indicators.registry import IndicatorRegistry, indicator_registry

__all__ = [
    "AssetInput",
    "FeatureInput",
    "IndicatorContext",
    "IndicatorDefinitionError",
    "IndicatorRegistry",
    "IndicatorResultInput",
    "IndicatorResultRow",
    "IndicatorSpec",
    "InputBase",
    "ObservationInput",
    "ParameterInput",
    "indicator",
    "indicator_registry",
]
