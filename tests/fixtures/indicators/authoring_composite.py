"""Copyable composite: consume a declared upstream without doing any I/O."""

from collections.abc import Iterable
from typing import Any

from ghsci.indicators import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    indicator,
)


@indicator(
    slug="example_population_plus_one",
    name="Example population plus one",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people",
    inputs={
        "upstream": IndicatorResultInput(
            dependency_indicator_slug="example_scaled_population",
            projection="values_with_nulls",
        )
    },
)
def population_plus_one(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> Iterable[IndicatorResultRow]:
    for feature_id, value in inputs["upstream"].items():
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=None if value is None else value + 1,
            quality_flag="null" if value is None else "ok",
        )
