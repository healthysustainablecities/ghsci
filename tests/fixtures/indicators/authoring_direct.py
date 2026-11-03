"""Copyable direct-indicator example: scale a supplied numeric observation."""

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, PositiveFloat

from ghsci.indicators import (
    IndicatorContext,
    IndicatorResultRow,
    MetricPublication,
    ObservationInput,
    indicator,
)


class ScaleParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    factor: PositiveFloat = 2.0


@indicator(
    slug="example_scaled_population",
    name="Example scaled population",
    # A published indicator's topic is its category.
    category="city_profile",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people",
    valid_min=0,
    inputs={
        "population": ObservationInput(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
            projection="values_with_nulls",
        )
    },
    parameters=ScaleParameters,
    publication=MetricPublication(
        label="Example scaled population",
        summary="A demonstration formula, not a scientific population estimate.",
        unit_label="people",
    ),
)
def scaled_population(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: ScaleParameters,
) -> Iterable[IndicatorResultRow]:
    for feature_id, value in inputs["population"].items():
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=None if value is None else value * params.factor,
            quality_flag="null" if value is None else "ok",
        )
