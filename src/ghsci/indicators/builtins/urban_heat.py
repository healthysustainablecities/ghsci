"""The urban heat vulnerability index, GUHVI (ADR 0019), as ``UrbanHeatLoader``
computes it by legacy's method (branch ``earth-engine``): the three sub-indices, the
index and its class, each published as the loader wrote it, and land surface
temperature, a step towards its population-weighted form. The other nine inputs are
data, shown as map layers. Only the share of people in the most vulnerable class and
the share with an index are computed here.

The loader does the scoring; this module reads its grid layers only, and imports nothing
of the loaders but ``_heat_keys`` (the indicators' code hash follows their imports).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from ghsci.indicators._analysed_cells import PLANAR_FRACTION_ATTRIBUTE
from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.loaders.builtins._heat_keys import INPUT_COLUMNS, LEGACY_RESULT_KEYS

_SCORE = "score (0 to 100)"
_MOST_VULNERABLE_CLASS = 5


@dataclass(frozen=True)
class HeatInput:
    """One input of the index, read on each grid cell as the step its
    population-weighted form is made from. Data, not an indicator (``IndicatorSpec``):
    never listed, and kept only for the run that reads it; its per-cell values are a
    map layer."""

    key: str
    """The ``UrbanHeatLoader`` grid layer."""
    slug: str
    name: str
    unit: str
    publication: None = None
    default_display: Literal["shown"] = "shown"
    result_storage: Literal["intermediate"] = "intermediate"
    valid_min: float | None = None
    valid_max: float | None = None


#: Land surface temperature, the one input whose population-weighted form is an
#: indicator: people's exposure to the hazard (as SDG 11.6.2 weights air quality).
#: The other nine are map layers only.
HEAT_INPUTS = (
    HeatInput(
        key=INPUT_COLUMNS["lst"][0],
        slug="urban_heat_land_surface_temp_c",
        name="Grid cell land surface temperature",
        unit="celsius",
    ),
)


@dataclass(frozen=True)
class HeatIndex:
    """One of legacy's results: a sub-index, the index or its class."""

    key: str
    """The ``UrbanHeatLoader`` grid layer (``LEGACY_RESULT_KEYS``)."""
    slug: str
    name: str
    publication: MetricLabel
    unit: str = "score_0_100"
    valid_min: float = 0.0
    valid_max: float = 100.0
    default_display: Literal["shown", "hidden"] = "shown"
    result_storage: Literal["persisted"] = "persisted"


HEAT_SUB_INDICES = (
    HeatIndex(
        key=LEGACY_RESULT_KEYS["hei"],
        slug="urban_heat_exposure_index",
        name="Grid cell heat exposure index",
        publication=MetricLabel(
            label="Heat exposure",
            order=5,
            summary="How hot an area gets compared with the rest of the city.",
            unit_label=_SCORE,
        ),
    ),
    HeatIndex(
        key=LEGACY_RESULT_KEYS["hsi"],
        slug="urban_heat_sensitivity_index",
        name="Grid cell heat sensitivity index",
        publication=MetricLabel(
            label="Heat sensitivity",
            order=6,
            summary="How much an area's ground and residents add to the harm of heat.",
            unit_label=_SCORE,
        ),
    ),
    HeatIndex(
        key=LEGACY_RESULT_KEYS["aci"],
        slug="urban_heat_adaptive_capability_index",
        name="Grid cell limited adaptive capability index",
        publication=MetricLabel(
            label="Limited capacity to adapt",
            order=7,
            summary="How hard it is for an area's residents to cope with heat.",
            unit_label=_SCORE,
        ),
    ),
)

GUHVI_SLUG = "urban_heat_guhvi"
CLASS_SLUG = "urban_heat_guhvi_class"
MOST_VULNERABLE_SLUG = "pct_urban_heat_guhvi_class_5_most_vulnerable"
MEASURED_SLUG = "pct_urban_heat_guhvi_measured"

_INDEX = (
    HeatIndex(
        key=LEGACY_RESULT_KEYS["guhvi"],
        slug=GUHVI_SLUG,
        name="Grid cell urban heat vulnerability index",
        publication=MetricLabel(
            label="Urban heat vulnerability",
            order=2,
            summary="How vulnerable an area is to heat compared with the rest of the city.",
            unit_label=_SCORE,
        ),
    ),
    HeatIndex(
        key=LEGACY_RESULT_KEYS["guhvi_class"],
        slug=CLASS_SLUG,
        name="Grid cell urban heat vulnerability class",
        publication=MetricLabel(
            label="Heat vulnerability class",
            order=3,
            summary="The city's areas in five equal groups, 5 being the most vulnerable.",
            unit_label="class (1 to 5)",
        ),
        unit="index",
        valid_min=1.0,
        valid_max=5.0,
    ),
)


def _raw_kernel(key: str) -> KernelBody:
    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> IndicatorResultBatch:
        # ``projection="values"`` already left out the nulls.
        values = inputs["value"]
        return IndicatorResultBatch(
            feature_ids=list(values),
            values=list(values.values()),
            lineage_json={"observation_attribute_key": key},
        )

    return kernel


def _build(spec: HeatInput | HeatIndex) -> tuple[dict[str, Any], KernelBody]:
    """One grid layer of ``UrbanHeatLoader``, as it was written."""
    return dict(
        publication=spec.publication,
        default_display=spec.default_display,
        result_storage=spec.result_storage,
        slug=spec.slug,
        name=spec.name,
        description=(
            f"The {spec.key!r} value of ``UrbanHeatLoader`` on each grid cell, "
            "by legacy's method."
        ),
        category=Topic.URBAN_HEAT,
        version="2",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit=spec.unit,
        valid_min=spec.valid_min,
        valid_max=spec.valid_max,
        aggregation_method="weighted_mean",
        inputs={
            "value": ObservationInput(
                attribute_key=spec.key,
                feature_type_slug="grid_cell",
                projection="values",
            ),
        },
    ), _raw_kernel(spec.key)


_REGISTERED = register_from_table(
    (*HEAT_INPUTS, *HEAT_SUB_INDICES, *_INDEX), _build, module=__name__
)


@indicator(
    slug=MOST_VULNERABLE_SLUG,
    publication=MetricLabel(
        label="People most vulnerable to heat",
        order=4,
        summary="People living in the city's most vulnerable fifth of areas.",
        unit_label="% of people",
        grid_unit_label="most vulnerable (0 or 100)",
    ),
    name="Grid cell in the most vulnerable class",
    description="100 if the cell is in class 5 of the index, else 0.",
    category=Topic.URBAN_HEAT,
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="score_0_100",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    inputs={
        "class": IndicatorResultInput(
            dependency_indicator_slug=CLASS_SLUG, projection="values"
        ),
    },
)
def pct_urban_heat_guhvi_class_5_most_vulnerable(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    classes = inputs["class"]
    return IndicatorResultBatch(
        feature_ids=list(classes),
        values=[
            100.0 if c == _MOST_VULNERABLE_CLASS else 0.0 for c in classes.values()
        ],
        lineage_json={"class": _MOST_VULNERABLE_CLASS},
    )


@indicator(
    slug=MEASURED_SLUG,
    publication=MetricLabel(
        label="People with a heat index",
        order=8,
        summary="People living where the heat index could be measured.",
        unit_label="% of people",
        grid_unit_label="measured (0 or 100)",
    ),
    # A coverage check on the index, not a result.
    default_display="hidden",
    name="Grid cell with a heat index",
    description=(
        "100 if the cell has the index, else 0. A cell without all three sub-indices "
        "has none, and none is filled in: this says how much of the city the index "
        "speaks for."
    ),
    category=Topic.URBAN_HEAT,
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="score_0_100",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    inputs={
        "index": IndicatorResultInput(
            dependency_indicator_slug=GUHVI_SLUG, projection="values"
        ),
        # every grid cell, with or without an index
        "inside": FeatureAttributeInput(
            feature_type_slug="grid_cell", attribute_key=PLANAR_FRACTION_ATTRIBUTE
        ),
    },
)
def pct_urban_heat_guhvi_measured(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    index = inputs["index"]
    cells = sorted(set(inputs["inside"]) | set(index), key=str)
    return IndicatorResultBatch(
        feature_ids=cells,
        values=[100.0 if cell in index else 0.0 for cell in cells],
        lineage_json={"index": GUHVI_SLUG},
    )


__all__ = [
    "CLASS_SLUG",
    "GUHVI_SLUG",
    "HEAT_INPUTS",
    "HEAT_SUB_INDICES",
    "MEASURED_SLUG",
    "MOST_VULNERABLE_SLUG",
    "HeatIndex",
    "HeatInput",
]
