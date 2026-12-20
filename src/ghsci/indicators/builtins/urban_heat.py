"""The urban heat vulnerability index, GUHVI (ADR 0019), as ``UrbanHeatLoader``
computes it by legacy's method (branch ``earth-engine``): its ten inputs on each grid
cell, the three sub-indices, the index and its class, each published as the loader
wrote it. Only the share of people in the most vulnerable class and the share with an
index are computed here.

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
    """One input of the index and its published form."""

    key: str
    """The ``UrbanHeatLoader`` grid layer."""
    slug: str
    name: str
    unit: str
    publication: MetricLabel
    valid_min: float | None = None
    valid_max: float | None = None
    default_display: Literal["shown", "hidden"] = "hidden"
    """An input of the index, not a result: off the Analysis list unless a project
    shows it. Land surface temperature, the one a reader asks for, is shown."""


HEAT_INPUTS = (
    HeatInput(
        key=INPUT_COLUMNS["lst"][0],
        slug="urban_heat_land_surface_temp_c",
        name="Grid cell land surface temperature",
        unit="celsius",
        default_display="shown",
        publication=MetricLabel(
            label="Land surface temperature",
            summary="How hot the ground gets in the hottest four months.",
            unit_label="°C",
        ),
    ),
    HeatInput(
        key=INPUT_COLUMNS["lsa"][0],
        slug="urban_heat_land_surface_albedo",
        name="Grid cell land surface albedo",
        unit="fraction",
        publication=MetricLabel(
            label="Surface reflectivity",
            summary="How much sunlight the ground reflects.",
            unit_label="albedo (0 to 1)",
        ),
    ),
    HeatInput(
        key=INPUT_COLUMNS["ndvi"][0],
        slug="urban_heat_ndvi",
        name="Grid cell hot-season NDVI",
        unit="index",
        publication=MetricLabel(
            label="Hot-season vegetation",
            summary="How green the land is in the hottest four months.",
            unit_label="NDVI (-1 to 1)",
        ),
        valid_min=-1.0,
        valid_max=1.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["ndbi"][0],
        slug="urban_heat_ndbi",
        name="Grid cell hot-season NDBI",
        unit="index",
        publication=MetricLabel(
            label="Built-up surface",
            summary="How built-up the land looks from above.",
            unit_label="NDBI (-1 to 1)",
        ),
        valid_min=-1.0,
        valid_max=1.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["lcz"][0],
        slug="urban_heat_local_climate_zone_ordered",
        name="Grid cell local climate zone rank",
        unit="index",
        publication=MetricLabel(
            label="Heat-keeping urban form",
            summary="How much heat the local climate zone keeps.",
            unit_label="rank (1 to 17)",
        ),
        valid_min=1.0,
        valid_max=17.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["popd"][0],
        slug="urban_heat_population_density_per_sqkm",
        name="Grid cell population density at the heat scale",
        unit="people_per_km2",
        publication=MetricLabel(
            label="Population density around each square",
            summary="How many people live in and around an area.",
            unit_label="people per km²",
        ),
        valid_min=0.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["popv"][0],
        slug="urban_heat_vulnerable_pop_pct",
        name="Grid cell share of people under 5 or 65 and over",
        unit="percent_0_100",
        publication=MetricLabel(
            label="Young children and older people",
            summary="People under 5 or aged 65 and over.",
            unit_label="% of people",
        ),
        valid_min=0.0,
        valid_max=100.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["cdr"][0],
        slug="urban_heat_child_dependency_ratio",
        name="Grid cell child dependency ratio",
        unit="percent",
        publication=MetricLabel(
            label="Child dependency",
            summary="Children under 15 for every 100 people of working age.",
            unit_label="children per 100",
        ),
        valid_min=0.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["shdi"][0],
        slug="urban_heat_subnational_hdi",
        name="Grid cell subnational human development deprivation",
        unit="score_0_100",
        publication=MetricLabel(
            label="Low human development",
            summary="How far the area falls short on health, schooling and income.",
            unit_label="deprivation (0 to 100)",
        ),
        valid_min=0.0,
        valid_max=100.0,
    ),
    HeatInput(
        key=INPUT_COLUMNS["imr"][0],
        slug="urban_heat_infant_mortality_rate",
        name="Grid cell infant mortality deprivation",
        unit="score_0_100",
        publication=MetricLabel(
            label="High infant mortality",
            summary="How high infant mortality is in the area.",
            unit_label="deprivation (0 to 100)",
        ),
        valid_min=0.0,
        valid_max=100.0,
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


HEAT_SUB_INDICES = (
    HeatIndex(
        key=LEGACY_RESULT_KEYS["hei"],
        slug="urban_heat_exposure_index",
        name="Grid cell heat exposure index",
        publication=MetricLabel(
            label="Heat exposure",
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
