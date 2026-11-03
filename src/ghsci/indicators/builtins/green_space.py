"""Green cover: the share of land that is green, from ``GreennessLoader``'s annual
Sentinel-2 NDVI (ADR 0019).

``green_share`` is the share of a feature's valid (cloud-free at least once) pixels
whose annual mean NDVI is at least the project's ``green_space.ndvi_threshold``; it
is written on the grid cells and on the unbuffered region (legacy's "overall
greenery" of the region's green map). These are its two publications, as percentages.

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
    # ``projection="values"`` already dropped the NULLs (no valid pixel) in SQL.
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
        "observation. The grid-grain twin of ``green_cover_pct``; a cell no clear "
        "pixel saw has no value."
    ),
    category=Topic.CITY_PROFILE,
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
    category=Topic.CITY_PROFILE,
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
