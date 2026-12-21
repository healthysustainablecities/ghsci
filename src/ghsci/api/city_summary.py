"""The city's whole-city figures, for the Overview's city summary.

Every published region-grain result, read at the analysis region, beside the
25-city reference the spatial report draws it against. The report
(``reports.build``) reads the same published results from the generation
snapshot and the same bundled reference, so the summary and the report print
the same numbers. Labels, units and topics are the portal metric catalog's
(``/catalog/metrics``), which the client already holds.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ghsci.api.indicator_service import IndicatorListItem
from ghsci.api.vocabulary import localized_metrics
from ghsci.i18n import BASE_LOCALE
from ghsci.indicators.access_views import WalkRule
from ghsci.indicators.builtins.walkability_benchmark import load_25city_reference
from ghsci.storage.ids import FeatureId


class CityReference(BaseModel):
    """The 25-city p25 / p50 / p75 of a city-level access share (percent)."""

    model_config = ConfigDict(frozen=True)

    p25: float
    p50: float
    p75: float


class CityFigure(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str
    value: float
    reference: CityReference | None = None
    basis_note: str | None = None
    """How the figure was formed: the catalog's region note. None for a figure the
    catalog does not publish."""
    walk: WalkRule | None = None
    """The walk an access share was scored with; None for any other figure."""


class CitySummaryResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    computed_at: datetime | None = None
    """When the newest of these results was computed: the summary's date."""
    methodology: str | None = None
    """The methodology the results were built with; two cities' figures
    compare only under the same one."""
    figures: list[CityFigure]
    heat_window: tuple[date, date] | None = None
    """First and last day of the surface-temperature period (the ``heat_season``
    window); None without heat."""


def heat_window_of(features: Iterable[Any]) -> tuple[date, date] | None:
    """The ``heat_season`` feature's window as first and last day (stored end
    exclusive); None when absent or malformed."""
    for feature in features:
        try:
            start, end = (
                date.fromisoformat(d) for d in (feature.attributes_json or {})["window"]
            )
        except (KeyError, TypeError, ValueError):
            continue
        if start < end:
            return start, end - timedelta(days=1)
    return None


def _scoped_value(
    values: dict[FeatureId, float | None], scope: set[FeatureId] | None
) -> float | None:
    """The first finite value at a feature in ``scope`` (``None`` = every feature)."""
    return next(
        (
            v
            for fid, v in sorted(values.items())
            if (scope is None or fid in scope) and v is not None and math.isfinite(v)
        ),
        None,
    )


def region_result_set(items: Iterable[IndicatorListItem], slug: str) -> UUID | None:
    """The result set of the computed numeric region result ``slug``; ``None`` when
    it is missing or not computed."""
    for item in items:
        if item.slug == slug and _is_computed_region_figure(item):
            return item.result_set_id
    return None


def region_value(
    items: Iterable[IndicatorListItem],
    values_for: Callable[[UUID], dict[FeatureId, float | None]],
    scope: set[FeatureId] | None,
    slug: str,
) -> float | None:
    """The computed numeric region result ``slug`` at the region in ``scope``;
    ``None`` when it is missing, not computed, or has no finite value there."""
    result_set_id = region_result_set(items, slug)
    if result_set_id is None:
        return None
    return _scoped_value(values_for(result_set_id), scope)


def _is_computed_region_figure(item: IndicatorListItem) -> bool:
    return (
        item.computed
        and item.result_grain == "region"
        and item.value_type == "numeric"
        and item.result_set_id is not None
    )


def city_figures(
    items: Iterable[IndicatorListItem],
    values_for: Callable[[UUID], dict[FeatureId, float | None]],
    scope: set[FeatureId] | None,
    methodology: str | None = None,
    locale: str = BASE_LOCALE,
    heat_window: tuple[date, date] | None = None,
    walks: Mapping[str, WalkRule] | None = None,
) -> CitySummaryResponse:
    """The computed numeric region results, each at the region in ``scope``
    (the analysis region; ``None`` = no scope recorded, every region counts),
    with its basis note, in ``locale``, and its walk of ``walks``. A result with no
    finite value there is left out."""
    from ghsci.indicators.metrics import published_metrics

    access = load_25city_reference().access
    notes = {
        grain.slug: grain.basis_note
        for metric in localized_metrics(published_metrics(), locale)
        for grain in metric.grains
        if grain.grain == "region"
    }
    figures: list[CityFigure] = []
    computed: list[datetime] = []
    for item in items:
        if not _is_computed_region_figure(item):
            continue
        assert item.result_set_id is not None
        value = _scoped_value(values_for(item.result_set_id), scope)
        if value is None:
            continue
        reference = access.get(item.slug)
        figures.append(
            CityFigure(
                slug=item.slug,
                value=value,
                reference=(
                    CityReference(
                        p25=reference.p25, p50=reference.p50, p75=reference.p75
                    )
                    if reference
                    else None
                ),
                basis_note=notes.get(item.slug),
                walk=(walks or {}).get(item.slug),
            )
        )
        if item.completed_at is not None:
            computed.append(item.completed_at)
    return CitySummaryResponse(
        computed_at=max(computed, default=None),
        methodology=methodology,
        figures=figures,
        heat_window=heat_window,
    )


__all__ = [
    "CityFigure",
    "CityReference",
    "CitySummaryResponse",
    "city_figures",
    "region_value",
]
