"""Destination summaries — how many destinations of each category an area holds.

Legacy GHSCI's ``_08_destination_summary``: per grid cell (``population_dest_summary``)
and per study region (``urban_dest_summary``), the number of destinations of each
category, with the region's count per km² (``dest_per_sqkm``) and per km² per 10,000
residents (``dest_per_sqkm_per_10kpop``).

Four indicators per category of the ``PoiLoader`` taxonomy
(``loaders/data/who_destinations.yaml``), generated from :data:`DESTINATIONS` — one
row per category, so a new category is one row:

- ``grid_dest_count_<key>`` — ``grid_cell``, ``direct``: destinations in each cell.
- ``dest_count_<key>`` — ``region``, ``direct``: destinations inside the unbuffered
  analysis region (legacy ``urban_study_region``).
- ``dest_per_sqkm_<key>`` — ``region``, ``composite``: that count over
  ``region_area_sqkm``.
- ``dest_per_sqkm_per_10kpop_<key>`` — ``region``, ``composite``: the count per km²
  over ``region_population`` / 10,000.

The two densities read the city's own area and population figures rather than
measuring them again, so the area rule (geodesic, or planar under ``legacy_v4_16``)
and the border-cell population rule are the ones those figures state.

**Counting.** A destination is a point (``PoiLoader`` emits one per venue), counted in
every area it intersects, its boundary included, as legacy's ``ST_Intersects``; the test
runs in the network's metric CRS, in the cell polygons the intersection counts use (the
exact lattice box under a methodology whose ``cell_bounds`` asks). Every cell and the
region emit a count, ``0`` included: legacy's ``GROUP BY`` leaves an empty cell or an
absent category out, which would read as unknown rather than none. Which venues are
destinations is the POI loader's: whether twin OSM elements of one venue merge is the
project's ``poi.conflation`` (``none`` by default: every element counts, as in legacy),
and how an element becomes a point is the methodology's ``destination_osm_model``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

import numpy as np
import shapely
import shapely.wkb

from ghsci.indicators._metric_labels import MetricLabel
from ghsci.indicators.builtins._accessibility_config import _CURATED_CRS
from ghsci.indicators.builtins._accessibility_core import _reproject
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins.accessibility import _cell_polygons, points_per_polygon
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
)
from ghsci.loaders.builtins.region import analysis_region
from ghsci.spatial.geo import reproject_coordinates
from ghsci.spatial.network_io import require_target_crs
from ghsci.storage.interfaces.feature import PointFeatures


class Destination(NamedTuple):
    """One destination category and the words a reader sees for it."""

    category_id: str
    """The ``PoiLoader`` taxonomy id the POIs carry (``attributes_json.category_id``)."""
    key: str
    """The slug suffix. The category id, except where the id already means something
    else in the catalog: the taxonomy's ``pt_any`` holds the OpenStreetMap stops only,
    while ``sp_access_pt_any_score`` is the best of GTFS and OpenStreetMap, so its
    counts take the key the OpenStreetMap stop scores use, ``pt_osm_any``."""
    noun: str
    """Plural, capitalised: the metric label, and the subject of its sentences."""


DESTINATIONS: tuple[Destination, ...] = (
    Destination(
        "fresh_food_market", "fresh_food_market", "Fresh food shops and markets"
    ),
    Destination("convenience", "convenience", "Convenience stores"),
    Destination("pt_any", "pt_osm_any", "Public transport stops"),
    Destination("restaurant", "restaurant", "Restaurants"),
    Destination("cafe", "cafe", "Cafes"),
    Destination("food_court", "food_court", "Food courts"),
    Destination("fast_food", "fast_food", "Fast food outlets"),
    Destination("pub", "pub", "Pubs"),
    Destination("bar", "bar", "Bars"),
)

_DESTINATION_POINTS = FeatureInput(
    feature_type_slug="poi", projection="points", attribute_keys=("category_id",)
)


def _network_crs(inputs: dict[str, Any]) -> str | None:
    """The network's metric CRS, read off its sentinel (no graph load), or ``None``."""
    sentinel = next((f for f in inputs["network"] if f.type_slug == "network"), None)
    return None if sentinel is None else require_target_crs(sentinel.attributes_json)


def _category_points(pois: PointFeatures, category_id: str, crs: str) -> Any:
    """The ``(n, 2)`` coordinates of one category's destinations, in ``crs``."""
    mask = np.asarray(pois.attributes["category_id"], dtype=object) == category_id
    x, y = reproject_coordinates(
        np.asarray(pois.x)[mask],
        np.asarray(pois.y)[mask],
        src_crs=_CURATED_CRS,
        dst_crs=crs,
    )
    return np.column_stack([x, y])


def _grid_count(category_id: str) -> KernelBody:
    def body(
        ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> IndicatorResultBatch:
        cells = list(inputs["grid_cells"])
        crs = _network_crs(inputs)
        if crs is None or not cells:
            return IndicatorResultBatch(feature_ids=[], values=[])
        polygons = _cell_polygons(
            cells,
            grid_cells_crs=_CURATED_CRS,
            network_crs=crs,
            exact_bounds=ctx.methodology.cell_bounds == "lattice",
        )
        points = _category_points(inputs["destinations"], category_id, crs)
        counts = points_per_polygon(points, polygons, predicate="intersects")
        return IndicatorResultBatch(
            feature_ids=[cell.id for cell in cells], values=counts.tolist()
        )

    return body


def _region_count(category_id: str) -> KernelBody:
    def body(
        _ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> Iterable[IndicatorResultRow]:
        region_feat = analysis_region(inputs["region"])
        crs = _network_crs(inputs)
        if region_feat is None or crs is None:
            return
        polygon4326 = shapely.wkb.loads(bytes.fromhex(region_feat.geometry_wkb_hex))
        region = _reproject(polygon4326, src_crs=_CURATED_CRS, dst_crs=crs)
        shapely.prepare(region)
        points = _category_points(inputs["destinations"], category_id, crs)
        count = np.count_nonzero(
            shapely.intersects_xy(region, points[:, 0], points[:, 1])
        )
        yield IndicatorResultRow(
            feature_id=region_feat.id,
            value=int(count),
            quality_flag="ok",
            lineage_json={"clip": "unbuffered_analysis_region"},
        )

    return body


def _ratio(numerator: str, denominator: str, scale: float) -> KernelBody:
    """``numerator / (denominator / scale)`` per region, where both have a value and
    the denominator is positive."""

    def body(
        _ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> Iterable[IndicatorResultRow]:
        for region_id, value in inputs[numerator].items():
            base = inputs[denominator].get(region_id)
            if base is not None and base > 0:
                yield IndicatorResultRow(
                    feature_id=region_id,
                    value=value / (base / scale),
                    quality_flag="ok",
                )

    return body


def _common(**kwargs: Any) -> dict[str, Any]:
    return dict(
        category="destinations",
        version="1",
        value_type="numeric",
        valid_min=0.0,
        **kwargs,
    )


def _build(row: tuple[str, Destination]) -> tuple[dict[str, Any], KernelBody]:
    measure, dest = row
    noun, things = dest.noun, dest.noun.lower()
    count = f"dest_count_{dest.key}"
    per_sqkm = f"dest_per_sqkm_{dest.key}"
    if measure == "grid_count":
        return _common(
            slug=f"grid_dest_count_{dest.key}",
            name=f"Destination count per grid cell: {things}",
            description=(
                f"Number of {dest.category_id!r} destinations in each grid cell "
                "(legacy ``population_dest_summary``), a point on a cell's edge "
                f"counted in every cell it touches; the grid-grain twin of {count!r}. "
                "Cells with none emit 0."
            ),
            metric_family=count,
            computation_kind="direct",
            result_grain="grid_cell",
            unit="count",
            aggregation_method="sum",
            inputs={
                "grid_cells": FeatureInput(
                    feature_type_slug="grid_cell", projection="spatial"
                ),
                "network": FeatureInput(feature_type_slug="network"),
                "destinations": _DESTINATION_POINTS,
            },
        ), _grid_count(dest.category_id)
    if measure == "count":
        return _common(
            publication=MetricLabel(
                label=noun,
                summary=f"{noun} in the study area.",
                unit_label=things,
                topic="destinations",
            ),
            slug=count,
            name=f"Regional destination count: {things}",
            description=(
                f"Number of {dest.category_id!r} destinations inside the unbuffered "
                "analysis region, its boundary included (legacy "
                "``urban_dest_summary.count``)."
            ),
            computation_kind="direct",
            result_grain="region",
            unit="count",
            aggregation_method="sum",
            inputs={
                "region": FeatureInput(feature_type_slug="region"),
                "network": FeatureInput(feature_type_slug="network"),
                "destinations": _DESTINATION_POINTS,
            },
        ), _region_count(dest.category_id)
    if measure == "per_sqkm":
        return _common(
            publication=MetricLabel(
                label=f"{noun} per km²",
                summary=f"{noun} per km² of the study area.",
                unit_label=f"{things} per km²",
                topic="destinations",
            ),
            slug=per_sqkm,
            name=f"Regional destination density: {things}",
            description=(
                f"{count!r} over 'region_area_sqkm': destinations per km² of the "
                "analysis region (legacy ``urban_dest_summary.dest_per_sqkm``)."
            ),
            computation_kind="composite",
            result_grain="region",
            unit="destinations_per_km2",
            aggregation_method="weighted_mean",
            inputs={
                "count": IndicatorResultInput(
                    dependency_indicator_slug=count, projection="values"
                ),
                "area": IndicatorResultInput(
                    dependency_indicator_slug="region_area_sqkm", projection="values"
                ),
            },
        ), _ratio("count", "area", 1.0)
    return _common(
        publication=MetricLabel(
            label=f"{noun} per km² per 10,000 residents",
            summary=f"{noun} per km² for every 10,000 people living in the study area.",
            unit_label=f"{things} per km² per 10,000 people",
            topic="destinations",
        ),
        slug=f"dest_per_sqkm_per_10kpop_{dest.key}",
        name=f"Regional destination density per 10,000 residents: {things}",
        description=(
            f"{per_sqkm!r} over 'region_population' / 10,000: destinations per km² per "
            "10,000 residents (legacy ``urban_dest_summary.dest_per_sqkm_per_10kpop``)."
        ),
        computation_kind="composite",
        result_grain="region",
        unit="destinations_per_km2_per_10k_people",
        aggregation_method="weighted_mean",
        inputs={
            "per_sqkm": IndicatorResultInput(
                dependency_indicator_slug=per_sqkm, projection="values"
            ),
            "population": IndicatorResultInput(
                dependency_indicator_slug="region_population", projection="values"
            ),
        },
    ), _ratio("per_sqkm", "population", 10_000.0)


_MEASURES = ("grid_count", "count", "per_sqkm", "per_sqkm_per_10kpop")

_REGISTERED = register_from_table(
    [(measure, dest) for dest in DESTINATIONS for measure in _MEASURES],
    _build,
    module=__name__,
)

__all__ = ["DESTINATIONS", "Destination"]
