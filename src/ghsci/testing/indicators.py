"""Small kernel-test adapter; production validation, no repositories or scheduler."""

from typing import Any

from ghsci._params import validate_params
from ghsci.indicators._result_writer import batch_rows, to_persisted_rows
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec, KernelFn
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultRow,
)


def evaluate_indicator(
    kernel: KernelFn,
    *,
    context: IndicatorContext,
    inputs: dict[str, Any],
    parameters: dict[str, Any] | None = None,
) -> list[IndicatorResultRow]:
    """Evaluate a decorated kernel with supplied resolved inputs.

    Applies the production parameter and value contracts, including columnar
    output, and returns kernel rows for ordinary assertions. This deliberately
    does not resolve inputs, validate feature existence, or test persistence;
    those are integration contracts, not formula-unit-test responsibilities.
    """
    spec: IndicatorSpec = getattr(kernel, "__indicator_spec__")  # noqa: B009 - callable protocol omits metadata
    params = validate_params(
        spec.parameters_model, parameters or {}, on_error=IndicatorWorkerError
    )
    output = kernel(context, inputs, params)
    rows = (
        batch_rows(output) if isinstance(output, IndicatorResultBatch) else list(output)
    )
    to_persisted_rows(spec, context.result_set_id, rows)
    return rows
