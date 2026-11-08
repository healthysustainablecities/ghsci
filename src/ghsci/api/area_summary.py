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
from ghsci.indicators.builtins.custom_areas import AREA_TWINS
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.custom_areas import (
    CELL_AREA_SHARES_ATTRIBUTE,
    CELL_PEOPLE_SHARES_ATTRIBUTE,
    FILE_COVERS_REGION_ATTRIBUTE,
    FILE_OVERLAPS_ATTRIBUTE,
)
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.feature import FeatureGeoJSONRow

_UNSERVED = frozenset({CELL_AREA_SHARES_ATTRIBUTE, CELL_PEOPLE_SHARES_ATTRIBUTE})
"""Attributes the summary does not serve: the stored cell shares are the kernels'
input, up to a megabyte on a city-wide file, and no reader of the summary uses them."""


class AreaIndicator(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str
    name: str
    unit: str | None = None
    region_slug: str | None = None
    """The region figure this is the twin of, which gives it reader copy and the city
    number to read it against. Set only on the figures a map may colour by."""


class AreaSummaryResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: Literal["FeatureCollection"] = "FeatureCollection"
    indicators: list[AreaIndicator]
    file_overlaps: bool
    """The file's polygons overlap, so colours would stack: the map draws outlines."""
    adds_up_to_region: bool
    """The areas' people add up to the region's, and the region's people-weighted
    figures are the areas' people-weighted mean (ADR 0021). False under legacy
    GHSCI 4.16, which counts the region's border cells whole and an area's by
    share; when the file's areas overlap; when they leave part of the region out
    (their analysed area sums to the region's within a relative 1e-3, the loader's
    ``file_covers_region``); when an area has no stored cell shares (no population
    configured: planar shares, which do not tile with the region's); and when there
    are no areas or no method to read."""
    features: list[dict[str, Any]]


def area_summary(
    items: Iterable[IndicatorListItem],
    values_for: Callable[[UUID], dict[FeatureId, float | None]],
    rows: list[FeatureGeoJSONRow],
    *,
    methodology: str | None,
) -> AreaSummaryResponse:
    """The current areas (``rows``) with every computed numeric figure of their grain.

    Without a finite value a figure is absent from a feature, not null, so a map's
    no-data test and a list's sort read one thing. ``methodology`` is the one the
    areas were built with (``adds_up_to_region``)."""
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
    return AreaSummaryResponse(
        indicators=[
            AreaIndicator(
                slug=item.slug,
                name=item.name,
                unit=item.unit,
                region_slug=AREA_TWINS.get(item.slug),
            )
            for item in computed
        ],
        file_overlaps=overlaps,
        adds_up_to_region=(
            bool(rows)
            and methodology is not None
            and resolve_methodology(methodology).population_border_cells == "share"
            and not overlaps
            and all(
                row.properties.get(FILE_COVERS_REGION_ATTRIBUTE) is True
                and row.properties.get(CELL_PEOPLE_SHARES_ATTRIBUTE) is not None
                for row in rows
            )
        ),
        features=feature_collection(merged, cap=len(merged)).features,
    )


__all__ = ["AreaIndicator", "AreaSummaryResponse", "area_summary"]
