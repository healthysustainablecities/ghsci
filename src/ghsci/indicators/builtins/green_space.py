"""The vegetation index and green cover, from ``GreennessLoader``'s annual
Sentinel-2 NDVI (ADR 0019).

``ndvi_mean`` is the vegetation index (NDVI) itself: the mean, over a feature's valid pixels, of
the year's mean NDVI. It is written on the grid cells and on the unbuffered region,
and published as measured, from -1 to 1.

``green_share`` is the share of a feature's valid (cloud-free at least once) pixels
whose annual mean NDVI is at least the project's ``green_space.ndvi_threshold``; it
is written on the grid cells and on the unbuffered region (legacy's "overall
greenery" of the region's green map), and published as a percentage.

Access to large public green space is a destination of the registry
(``destinations.py``, ``large_public_green_space``), not a member of this module.
"""

from __future__ import annotations

from typing import Any

from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultBatch,
    ObservationInput,
)


def _percent(values: dict[Any, float]) -> IndicatorResultBatch:
    # ``projection="values"`` already left out the nulls (no valid pixel).
    return IndicatorResultBatch(
        feature_ids=list(values),
        values=[100.0 * v for v in values.values()],
        lineage_json={"observation_attribute_key": "green_share"},
    )


@indicator(
    slug="grid_green_cover_pct",
    name="Grid cell green cover",
    description=(
        "Percentage of the cell's valid Sentinel-2 pixels whose annual mean NDVI is "
        "at least the green threshold (0.2 by default): 100 × its ``green_share`` "
        "value. The grid-grain twin of ``green_cover_pct``; a cell no clear "
        "pixel saw has no value."
    ),
    category=Topic.GREEN_SPACE,
    metric_family="green_cover_pct",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="percent",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    inputs={
        "green": ObservationInput(
            attribute_key="green_share",
            feature_type_slug="grid_cell",
            projection="values",
        ),
    },
)
def compute_grid_green_cover(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    return _percent(inputs["green"])


@indicator(
    publication=MetricLabel(
        label="Green cover",
        order=1,
        summary="The share of the study area whose vegetation is green in the year's imagery.",
        unit_label="%",
    ),
    slug="green_cover_pct",
    name="Regional green cover",
    description=(
        "Percentage of the unbuffered analysis region's valid Sentinel-2 pixels "
        "whose annual mean NDVI is at least the green threshold (0.2 by default): "
        "100 × the region's ``green_share`` observation (legacy's overall greenery "
        "share). Only in a project with green space enabled."
    ),
    category=Topic.GREEN_SPACE,
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="percent",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    inputs={
        "green": ObservationInput(
            attribute_key="green_share",
            feature_type_slug="region",
            projection="values",
        ),
    },
)
def compute_green_cover(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    return _percent(inputs["green"])


def _as_measured(values: dict[Any, float]) -> IndicatorResultBatch:
    return IndicatorResultBatch(
        feature_ids=list(values),
        values=list(values.values()),
        lineage_json={"observation_attribute_key": "ndvi_mean"},
    )


@indicator(
    slug="grid_green_index",
    name="Grid cell vegetation index (NDVI)",
    description=(
        "Mean, over the cell's valid Sentinel-2 pixels, of the year's mean NDVI: its "
        "``ndvi_mean`` value as measured. The grid-grain twin of "
        "``green_index``; a cell no clear pixel saw has no value."
    ),
    category=Topic.GREEN_SPACE,
    metric_family="green_index",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="index",
    valid_min=-1.0,
    valid_max=1.0,
    aggregation_method="weighted_mean",
    inputs={
        "ndvi": ObservationInput(
            attribute_key="ndvi_mean",
            feature_type_slug="grid_cell",
            projection="values",
        ),
    },
)
def compute_grid_green_index(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    return _as_measured(inputs["ndvi"])


@indicator(
    publication=MetricLabel(
        label="Vegetation index (NDVI)",
        order=2,
        summary="How green the land is over the year, from the year's satellite imagery.",
        unit_label="NDVI (-1 to 1)",
    ),
    slug="green_index",
    name="Regional vegetation index (NDVI)",
    description=(
        "Mean, over the unbuffered analysis region's valid Sentinel-2 pixels, of the "
        "year's mean NDVI: the region's ``ndvi_mean`` observation as measured, on the "
        "pixels and not averaged from the cells."
    ),
    category=Topic.GREEN_SPACE,
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="index",
    valid_min=-1.0,
    valid_max=1.0,
    aggregation_method="weighted_mean",
    inputs={
        "ndvi": ObservationInput(
            attribute_key="ndvi_mean",
            feature_type_slug="region",
            projection="values",
        ),
    },
)
def compute_green_index(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    return _as_measured(inputs["ndvi"])
