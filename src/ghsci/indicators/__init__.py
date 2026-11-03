"""Public indicator authoring and execution interfaces.

Decorated definitions declare inputs, parameters, result shape, optional bundled
scientific resources and publication metadata. Builtins register through explicit
imports; catalog manifests and portal families are projections of definitions.
"""

# Side-effect import: registers every builtin kernel.
from ghsci.indicators import builtins as _builtins  # noqa: E402, F401
from ghsci.indicators._metric_labels import MetricLabel as MetricPublication
from ghsci.indicators._metric_labels import Topic
from ghsci.indicators.decorator import (
    IndicatorDefinitionError,
    IndicatorSpec,
    indicator,
)
from ghsci.indicators.idl import (
    AssetInput,
    FeatureAttributeInput,
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
    InputBase,
    ObservationInput,
    ParameterInput,
)

# Validate the complete, explicitly imported builtin catalog at startup, before
# a malformed family can turn the first catalog HTTP request into an error.
from ghsci.indicators.metrics import metric_publications as _metric_publications
from ghsci.indicators.registry import IndicatorRegistry, indicator_registry
from ghsci.indicators.worker import IndicatorWorker, IndicatorWorkerError

_metric_publications()

__all__ = [
    "AssetInput",
    "FeatureAttributeInput",
    "FeatureInput",
    "IndicatorContext",
    "IndicatorDefinitionError",
    "IndicatorRegistry",
    "IndicatorResultInput",
    "IndicatorResultBatch",
    "IndicatorResultRow",
    "IndicatorSpec",
    "IndicatorWorker",
    "IndicatorWorkerError",
    "InputBase",
    "MetricPublication",
    "ObservationInput",
    "ParameterInput",
    "Topic",
    "indicator",
    "indicator_registry",
]
