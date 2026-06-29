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

# Side-effect import: registers every builtin kernel.
from ghsci.indicators import builtins as _builtins  # noqa: E402, F401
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
from ghsci.indicators.materialization import (
    IndicatorMaterializationKey,
    IndicatorMaterializationKind,
)
from ghsci.indicators.registry import IndicatorRegistry, indicator_registry
from ghsci.indicators.worker import IndicatorWorker, IndicatorWorkerError

__all__ = [
    "AssetInput",
    "FeatureInput",
    "IndicatorContext",
    "IndicatorDefinitionError",
    "IndicatorMaterializationKey",
    "IndicatorMaterializationKind",
    "IndicatorRegistry",
    "IndicatorResultInput",
    "IndicatorResultRow",
    "IndicatorSpec",
    "IndicatorWorker",
    "IndicatorWorkerError",
    "InputBase",
    "ObservationInput",
    "ParameterInput",
    "indicator",
    "indicator_registry",
]
