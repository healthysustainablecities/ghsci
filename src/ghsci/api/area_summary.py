"""Every custom area with its published figures, for the Analysis areas panel.

One GeoJSON FeatureCollection serves the map, the list and the CSV: a feature carries
each computed figure in its properties under the indicator's slug, as a result tile
carries one, so the map paints ``["get", slug]`` with nothing to join. Colouring and
classing are the client's (``$lib/choropleth``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ghsci.api.indicator_service import IndicatorListItem
from ghsci.api.layers_service import feature_collection
from ghsci.indicators.builtins.custom_areas import (
    AREA_TWINS,
    AreasShortfall,
    areas_add_up,
    areas_population,
    areas_shortfall,
)
from ghsci.loaders.builtins._custom_area_file import FILE_OVERLAPS_ATTRIBUTE
from ghsci.loaders.builtins._custom_area_shares import (
    CELL_AREA_SHARES_ATTRIBUTE,
    CELL_PEOPLE_SHARES_ATTRIBUTE,
)
from ghsci.reports.build import AREA_MAPS, MAPS
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.feature import FeatureGeoJSONRow

_UNSERVED = frozenset({CELL_AREA_SHARES_ATTRIBUTE, CELL_PEOPLE_SHARES_ATTRIBUTE})
"""Attributes the summary does not serve: the stored cell shares are the kernels'
input, up to a megabyte on a city-wide file, and no reader of the summary uses them."""

_COPY_SLUGS: dict[str, str] = {
    **{area: MAPS[name] for name, area in AREA_MAPS.items()},
    **AREA_TWINS,
}
"""Custom-area slug → the slug whose catalog copy reads it: its region twin, else,
for a figure the report maps, the grid indicator that map shows. The figures the
Areas panel may offer; a count, which would paint polygon size, is not one."""


class AreaIndicator(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str
    name: str
    unit: str | None = None
    copy_slug: str | None = None
    """The indicator whose catalog copy (label, summary, unit label) reads this figure.
    Set only on the figures the Areas panel may offer."""
    region_slug: str | None = None
    """The region figure this is the twin of: the city number to read it against."""


class AreaSummaryResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: Literal["FeatureCollection"] = "FeatureCollection"
    indicators: list[AreaIndicator]
    file_overlaps: bool
    """The file's polygons overlap, so colours would stack: the map draws outlines."""
    adds_up_to_region: bool
    """The areas' ``area_population`` sums to the region's ``region_population`` within
    a relative 1e-6 (ADR 0021)."""
    shortfall: AreasShortfall | None
    """Why the areas do not add up (``areas_shortfall``); None when they do, and while
    either population is not yet known."""
    areas_population: float | None
    """The sum of the areas' ``area_population``; None when an area has none."""
    region_population: float | None
    """The region's population, which the areas are read against."""
    features: list[dict[str, Any]]


def area_summary(
    items: Iterable[IndicatorListItem],
    values_for: Callable[[UUID], dict[FeatureId, float | None]],
    rows: list[FeatureGeoJSONRow],
    *,
    region_population: float | None,
    methodology: str | None,
) -> AreaSummaryResponse:
    """The current areas (``rows``) with every computed numeric figure of their grain.

    Without a finite value a figure is absent from a feature, not null, so a map's
    no-data test and a list's sort read one thing. ``adds_up_to_region`` is true when
    the areas' ``area_population`` sums to ``region_population`` within a relative
    ``ADDS_UP_RELATIVE_TOLERANCE``, and ``shortfall`` says why not under the
    ``methodology`` the results were computed with (None: no run yet, so none)."""
    computed = [
        item
        for item in items
        if item.computed
        and item.result_grain == "custom_area"
        and item.value_type == "numeric"
        and item.result_set_id is not None
    ]
    figures: dict[FeatureId, dict[str, float]] = {row.id: {} for row in rows}
    for item in computed:
        assert item.result_set_id is not None
        for feature_id, value in values_for(item.result_set_id).items():
            if value is not None and math.isfinite(value) and feature_id in figures:
                figures[feature_id][item.slug] = value
    merged = [
        row.model_copy(
            update={
                "properties": {
                    **{
                        key: value
                        for key, value in row.properties.items()
                        if key not in _UNSERVED
                    },
                    **figures[row.id],
                }
            }
        )
        for row in rows
    ]
    overlaps = any(row.properties.get(FILE_OVERLAPS_ATTRIBUTE) for row in rows)
    area_people = [figures[row.id].get("area_population") for row in rows]
    adds_up = areas_add_up(area_people, region_population)
    return AreaSummaryResponse(
        indicators=[
            AreaIndicator(
                slug=item.slug,
                name=item.name,
                unit=item.unit,
                copy_slug=_COPY_SLUGS.get(item.slug),
                region_slug=AREA_TWINS.get(item.slug),
            )
            for item in computed
        ],
        file_overlaps=overlaps,
        adds_up_to_region=adds_up,
        shortfall=areas_shortfall(
            area_people=area_people,
            region_population=region_population,
            methodology=methodology,
        ),
        areas_population=areas_population(area_people),
        region_population=region_population,
        features=feature_collection(merged, cap=len(merged)).features,
    )


__all__ = ["AreaIndicator", "AreaSummaryResponse", "area_summary"]
