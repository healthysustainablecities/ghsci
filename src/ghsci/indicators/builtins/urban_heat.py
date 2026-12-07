"""The urban heat vulnerability index, GUHVI (ADR 0019): from ``UrbanHeatLoader``'s
inputs to scores, sub-indices, the index, classes and the most vulnerable fifth.

Each row of :data:`HEAT_INPUTS` is one input and how it scores, so the table is the
method. An input scores 0 to 100 within the city, over a range taken from the cells
inside the region whose squares are mostly land (``heat_min_land_share``): a sliver of
coast would otherwise set the city's coolest value and squeeze every other cell. Every
cell still scores, clamped to that range. Three inputs have a fixed range of 0 to 100.

A sub-index is the mean of its pillar's scores, the index is the mean of the three
sub-indices, and classes are the city's quintiles of the index. A cell without all three
sub-indices has no index. Nobody living in a cell scores 0 where the input describes
people. The directions and equal weights are legacy's (branch ``earth-engine``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from ghsci.indicators._analysed_cells import PLANAR_FRACTION_ATTRIBUTE
from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._params import HeatIndexParams
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    ObservationInput,
)

Pillar = Literal["exposure", "sensitivity", "adaptive_capability"]

_LAND_SHARE = "heat_land_share"
#: ``UrbanHeatLoader``'s mark for a layer measured on a cell's own pixels.
OWN_PIXELS = "_cell"
_SCORE = "score (0 to 100)"
_ROBUST_PERCENTILES = (5, 95)
_QUINTILES = (20, 40, 60, 80)
_MOST_VULNERABLE_CLASS = 5


@dataclass(frozen=True)
class HeatInput:
    """One input of the index, its published form and how it scores."""

    key: str
    """The ``UrbanHeatLoader`` observation."""
    slug: str
    name: str
    unit: str
    publication: MetricLabel
    pillar: Pillar
    valid_min: float | None = None
    valid_max: float | None = None
    reversed: bool = False
    """A higher value lowers the score: reflective, vegetated ground stays cooler."""
    fixed_range: bool = False
    """Scores on 0 to 100 as it stands, not on the city's range."""
    nobody_is_zero: bool = False
    """A cell with no value has nobody in it, so it scores 0."""
    own_pixels: bool = False
    """A satellite layer, finer than the squares the index is defined on: its
    published map is the cell's own pixels (``own_slug``), while the index, the city
    figure and the custom areas' go on reading the squares' value, under ``slug``.
    Both are one metric (``slug`` is its family)."""

    @property
    def own_slug(self) -> str:
        return f"{self.slug}{OWN_PIXELS}"


HEAT_INPUTS = (
    HeatInput(
        key="lst_c",
        own_pixels=True,
        slug="urban_heat_land_surface_temp_c",
        name="Grid cell land surface temperature",
        unit="celsius",
        publication=MetricLabel(
            label="Land surface temperature",
            summary="How hot the ground gets in the hottest four months.",
            unit_label="°C",
        ),
        pillar="exposure",
    ),
    HeatInput(
        key="albedo",
        own_pixels=True,
        slug="urban_heat_land_surface_albedo",
        name="Grid cell land surface albedo",
        unit="fraction",
        publication=MetricLabel(
            label="Surface reflectivity",
            summary="How much sunlight the ground reflects.",
            unit_label="albedo (0 to 1)",
        ),
        pillar="sensitivity",
        reversed=True,
    ),
    HeatInput(
        key="ndvi_hot",
        own_pixels=True,
        slug="urban_heat_ndvi",
        name="Grid cell hot-season NDVI",
        unit="index",
        publication=MetricLabel(
            label="Hot-season vegetation",
            summary="How green the land is in the hottest four months.",
            unit_label="NDVI (-1 to 1)",
        ),
        pillar="sensitivity",
        valid_min=-1.0,
        valid_max=1.0,
        reversed=True,
    ),
    HeatInput(
        key="ndbi",
        own_pixels=True,
        slug="urban_heat_ndbi",
        name="Grid cell hot-season NDBI",
        unit="index",
        publication=MetricLabel(
            label="Built-up surface",
            summary="How built-up the land looks from above.",
            unit_label="NDBI (-1 to 1)",
        ),
        pillar="sensitivity",
        valid_min=-1.0,
        valid_max=1.0,
    ),
    HeatInput(
        key="lcz_rank",
        slug="urban_heat_local_climate_zone_ordered",
        name="Grid cell local climate zone rank",
        unit="index",
        publication=MetricLabel(
            label="Heat-keeping urban form",
            summary="How much heat the local climate zone keeps.",
            unit_label="rank (1 to 17)",
        ),
        pillar="sensitivity",
        valid_min=1.0,
        valid_max=17.0,
    ),
    HeatInput(
        key="pop_density",
        slug="urban_heat_population_density_per_sqkm",
        name="Grid cell population density at the heat scale",
        unit="people_per_km2",
        publication=MetricLabel(
            label="Population density around each square",
            summary="How many people live in and around an area.",
            unit_label="people per km²",
        ),
        pillar="sensitivity",
        valid_min=0.0,
    ),
    HeatInput(
        key="popv_pct",
        slug="urban_heat_vulnerable_pop_pct",
        name="Grid cell share of people under 5 or 65 and over",
        unit="percent_0_100",
        publication=MetricLabel(
            label="Young children and older people",
            summary="People under 5 or aged 65 and over.",
            unit_label="% of people",
        ),
        pillar="sensitivity",
        valid_min=0.0,
        valid_max=100.0,
        nobody_is_zero=True,
    ),
    HeatInput(
        key="cdr",
        slug="urban_heat_child_dependency_ratio",
        name="Grid cell child dependency ratio",
        unit="percent",
        publication=MetricLabel(
            label="Child dependency",
            summary="Children under 15 for every 100 people of working age.",
            unit_label="children per 100",
        ),
        pillar="adaptive_capability",
        valid_min=0.0,
        fixed_range=True,
        nobody_is_zero=True,
    ),
    HeatInput(
        key="shdi",
        slug="urban_heat_subnational_hdi",
        name="Grid cell subnational human development deprivation",
        unit="score_0_100",
        publication=MetricLabel(
            label="Low human development",
            summary="How far the area falls short on health, schooling and income.",
            unit_label="deprivation (0 to 100)",
        ),
        pillar="adaptive_capability",
        valid_min=0.0,
        valid_max=100.0,
        fixed_range=True,
    ),
    HeatInput(
        key="imr",
        slug="urban_heat_infant_mortality_rate",
        name="Grid cell infant mortality deprivation",
        unit="score_0_100",
        publication=MetricLabel(
            label="High infant mortality",
            summary="How high infant mortality is in the area.",
            unit_label="deprivation (0 to 100)",
        ),
        pillar="adaptive_capability",
        valid_min=0.0,
        valid_max=100.0,
        fixed_range=True,
    ),
)


@dataclass(frozen=True)
class HeatIndex:
    """A sub-index: the mean of its pillar's scores."""

    pillar: Pillar
    slug: str
    name: str
    publication: MetricLabel


HEAT_SUB_INDICES = (
    HeatIndex(
        pillar="exposure",
        slug="urban_heat_exposure_index",
        name="Grid cell heat exposure index",
        publication=MetricLabel(
            label="Heat exposure",
            summary="How hot an area gets compared with the rest of the city.",
            unit_label=_SCORE,
        ),
    ),
    HeatIndex(
        pillar="sensitivity",
        slug="urban_heat_sensitivity_index",
        name="Grid cell heat sensitivity index",
        publication=MetricLabel(
            label="Heat sensitivity",
            summary="How much an area's ground and residents add to the harm of heat.",
            unit_label=_SCORE,
        ),
    ),
    HeatIndex(
        pillar="adaptive_capability",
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


def _is_inside(share: float | None, ctx: IndicatorContext) -> bool:
    """Whether a cell counts as the city: unknown is not small, as in
    ``_analysed_cells``, and a methodology with no minimum takes any share."""
    if share is None:
        return True
    minimum = ctx.methodology.grid_cell_min_inside
    return share > 0 if minimum is None else share >= minimum


def _range(
    values: np.ndarray, reference: np.ndarray, params: HeatIndexParams
) -> tuple[float, float] | None:
    """The city's range of an input, from the cells in ``reference``; ``None`` without
    two different values, which an input cannot score on."""
    held = values[reference & np.isfinite(values)]
    if held.size == 0:
        return None
    if params.heat_normalisation == "robust":
        low, high = np.percentile(held, _ROBUST_PERCENTILES)
    else:
        low, high = held.min(), held.max()
    return (float(low), float(high)) if high > low else None


def heat_scores(
    spec: HeatInput,
    values: np.ndarray,
    bounds: tuple[float, float] | None,
) -> np.ndarray:
    """``values`` on 0 to 100 over ``bounds``, reversed if the input asks, clamped; NaN
    where an input has no value, or 0 if that means nobody lives there."""
    if bounds is None:
        scores = np.full(values.shape, np.nan)
    else:
        low, high = bounds
        scale = (high - values if spec.reversed else values - low) / (high - low)
        scores = np.clip(scale * 100, 0, 100)
    return np.where(np.isnan(values), 0.0, scores) if spec.nobody_is_zero else scores


def _pillar_kernel(index: HeatIndex) -> KernelBody:
    specs = [s for s in HEAT_INPUTS if s.pillar == index.pillar]

    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> IndicatorResultBatch:
        cells = sorted({cell for spec in specs for cell in inputs[spec.key]}, key=str)
        scored = any(not spec.fixed_range for spec in specs)
        reference = np.ones(len(cells), bool)
        if scored:
            inside, valid = inputs["inside"], inputs[_LAND_SHARE]
            reference = np.array(
                [
                    _is_inside(inside.get(cell), ctx)
                    and (valid.get(cell) or 0.0) >= params.heat_min_land_share
                    for cell in cells
                ],
                bool,
            )
        scores = []
        ranges: dict[str, tuple[float, float] | None] = {}
        for spec in specs:
            rows = inputs[spec.key]
            values = np.array(
                [np.nan if rows.get(c) is None else rows[c] for c in cells], float
            )
            bounds = (
                (0.0, 100.0) if spec.fixed_range else _range(values, reference, params)
            )
            ranges[spec.key] = bounds
            scores.append(heat_scores(spec, values, bounds))
        stack = np.stack(scores)
        with_score = np.isfinite(stack).any(axis=0)
        means = (
            np.nansum(stack, axis=0)[with_score]
            / np.isfinite(stack).sum(axis=0)[with_score]
        )
        return IndicatorResultBatch(
            feature_ids=[c for c, kept in zip(cells, with_score, strict=True) if kept],
            values=[float(v) for v in means],
            lineage_json={
                "ranges": ranges,
                "cells_setting_the_range": int(reference.sum()),
            },
        )

    return kernel


def _raw_kernel(key: str) -> KernelBody:
    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> IndicatorResultBatch:
        # ``projection="values"`` already dropped the NULLs in SQL.
        values = inputs["value"]
        return IndicatorResultBatch(
            feature_ids=list(values),
            values=list(values.values()),
            lineage_json={"observation_attribute_key": key},
        )

    return kernel


def _build_raw(spec: HeatInput) -> tuple[dict[str, Any], KernelBody]:
    return dict(
        # a satellite layer is published on the cell's own pixels (``_build_own``)
        publication=None if spec.own_pixels else spec.publication,
        slug=spec.slug,
        name=spec.name,
        description=(
            f"The {spec.key!r} observation of ``UrbanHeatLoader`` on each grid cell, "
            "one input of the urban heat vulnerability index, on the squares the "
            "index is defined on."
        ),
        category=Topic.URBAN_HEAT,
        version="1",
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


def _build_own(spec: HeatInput) -> tuple[dict[str, Any], KernelBody]:
    """The map of a satellite input: what the layer shows in each cell itself. The
    index does not read it; the squares' value (``_build_raw``) is the method's."""
    key = f"{spec.key}{OWN_PIXELS}"
    return dict(
        publication=spec.publication,
        slug=spec.own_slug,
        # one metric with the squares' value: this is its map, that its city figure
        metric_family=spec.slug,
        name=f"{spec.name}, on the cell's own pixels",
        description=(
            f"The {key!r} observation of ``UrbanHeatLoader``: the layer's land "
            "pixels averaged over each grid cell itself. For looking at the input; "
            f"the index reads {spec.slug!r}, on its squares."
        ),
        category=Topic.URBAN_HEAT,
        version="1",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit=spec.unit,
        valid_min=spec.valid_min,
        valid_max=spec.valid_max,
        aggregation_method="weighted_mean",
        inputs={
            "value": ObservationInput(
                attribute_key=key,
                feature_type_slug="grid_cell",
                projection="values",
            ),
        },
    ), _raw_kernel(key)


def _build_index(index: HeatIndex) -> tuple[dict[str, Any], KernelBody]:
    specs = [s for s in HEAT_INPUTS if s.pillar == index.pillar]
    scored = any(not spec.fixed_range for spec in specs)
    inputs: dict[str, Any] = {
        spec.key: ObservationInput(
            attribute_key=spec.key,
            feature_type_slug="grid_cell",
            projection="values_with_nulls" if spec.nobody_is_zero else "values",
        )
        for spec in specs
    }
    if scored:
        inputs[_LAND_SHARE] = ObservationInput(
            attribute_key=_LAND_SHARE,
            feature_type_slug="grid_cell",
            projection="values",
        )
        inputs["inside"] = FeatureAttributeInput(
            feature_type_slug="grid_cell", attribute_key=PLANAR_FRACTION_ATTRIBUTE
        )
    return dict(
        publication=index.publication,
        slug=index.slug,
        name=index.name,
        description=(
            "The mean of the 0 to 100 scores of: "
            f"{', '.join(spec.key for spec in specs)}. Higher is more vulnerable."
        ),
        category=Topic.URBAN_HEAT,
        version="1",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="score_0_100",
        valid_min=0.0,
        valid_max=100.0,
        aggregation_method="weighted_mean",
        **({"parameters": HeatIndexParams} if scored else {}),
        inputs=inputs,
    ), _pillar_kernel(index)


_RAW = register_from_table(HEAT_INPUTS, _build_raw, module=__name__)
_OWN = register_from_table(
    [spec for spec in HEAT_INPUTS if spec.own_pixels], _build_own, module=__name__
)
_SUB_INDICES = register_from_table(HEAT_SUB_INDICES, _build_index, module=__name__)


@indicator(
    publication=MetricLabel(
        label="Urban heat vulnerability",
        summary="How vulnerable an area is to heat compared with the rest of the city.",
        unit_label=_SCORE,
    ),
    slug=GUHVI_SLUG,
    name="Grid cell urban heat vulnerability index",
    description=(
        "The mean of the exposure, sensitivity and limited adaptive capability "
        "sub-indices. A cell without all three has no index."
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
        index.pillar: IndicatorResultInput(
            dependency_indicator_slug=index.slug, projection="values"
        )
        for index in HEAT_SUB_INDICES
    },
)
def urban_heat_guhvi(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    parts = [inputs[index.pillar] for index in HEAT_SUB_INDICES]
    cells = sorted(set.intersection(*(set(part) for part in parts)), key=str)
    return IndicatorResultBatch(
        feature_ids=cells,
        values=[float(np.mean([part[c] for part in parts])) for c in cells],
        lineage_json={"sub_indices": [index.slug for index in HEAT_SUB_INDICES]},
    )


def heat_classes(values: np.ndarray, reference: np.ndarray) -> tuple[np.ndarray, Any]:
    """Each value's class, 1 to 5, by the quintiles of the values in ``reference``: a
    value on a cut-off belongs to the lower class. Returns the cut-offs too."""
    cuts = np.percentile(values[reference], _QUINTILES)
    return 1 + np.searchsorted(cuts, values, side="left"), cuts


@indicator(
    publication=MetricLabel(
        label="Heat vulnerability class",
        summary="The city's areas in five equal groups, 5 being the most vulnerable.",
        unit_label="class (1 to 5)",
    ),
    slug=CLASS_SLUG,
    name="Grid cell urban heat vulnerability class",
    description=(
        "The cell's quintile of the index among the cells inside the region, computed "
        "exactly; 5 is the most vulnerable."
    ),
    category=Topic.URBAN_HEAT,
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="index",
    valid_min=1.0,
    valid_max=5.0,
    aggregation_method="weighted_mean",
    inputs={
        "index": IndicatorResultInput(
            dependency_indicator_slug=GUHVI_SLUG, projection="values"
        ),
        "inside": FeatureAttributeInput(
            feature_type_slug="grid_cell", attribute_key=PLANAR_FRACTION_ATTRIBUTE
        ),
    },
)
def urban_heat_guhvi_class(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    cells = list(inputs["index"])
    reference = np.array(
        [_is_inside(inputs["inside"].get(cell), ctx) for cell in cells], bool
    )
    if not reference.any():
        return IndicatorResultBatch(feature_ids=[], values=[], lineage_json={})
    values = np.array(list(inputs["index"].values()), float)
    classes, cuts = heat_classes(values, reference)
    return IndicatorResultBatch(
        feature_ids=cells,
        values=[float(c) for c in classes],
        lineage_json={"quintile_cut_offs": [float(c) for c in cuts]},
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
    "OWN_PIXELS",
    "HeatIndex",
    "HeatInput",
    "heat_classes",
    "heat_scores",
]
