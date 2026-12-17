"""``GET /api/v1/projects/{project_id}/access/{key}/view`` — an access view: the
walking distance to ``key`` read at the reader's threshold, scoring and statistic,
per region or per custom area of one file (``ghsci.indicators.access_views``).

Computed per request and never stored. The route alone decides whether the request
is the published method: the view it builds from the query (a parameter left out is
the published one's) equals the published view. Only then is it read as published
and answered with ``exploratory: false``; a client cannot say so itself.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.dependencies import get_control_plane, get_db_gate
from ghsci.api.map_generation import published_snapshot
from ghsci.api.openapi import problem_responses
from ghsci.api.project_db import ensure_project_readable, open_project_backend_or_404
from ghsci.api.vocabulary import LocaleDep, translate
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators.access_views import (
    VIEWS_UNAVAILABLE_KEY,
    VIEWS_UNAVAILABLE_REASON,
    AccessView,
    BeyondHorizonError,
    area_view,
    methodology_of,
    published_view,
    region_view,
    search_horizon,
    views_available,
)
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.custom_areas import area_slug
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    grid_distance_slug,
)
from ghsci.indicators.registry import indicator_registry
from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.grid_layers import result_set_values
from ghsci.storage.ids import FeatureId

router = APIRouter(prefix="/api/v1/projects", tags=["access"])

Scoring = Literal["binary", "soft_threshold"]
Statistic = Literal["share_within", "median_distance"]


class AccessViewGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feature_id: UUID
    name: str | None
    value: float | None
    """The share 0-100, or the median distance in metres (``None``: beyond the
    search horizon, or a group with no people)."""


class AreaFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    """What ``unit=area:<source_id>`` names."""
    name: str | None
    """The file as uploaded, when known."""


class AccessViewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    unit: str
    published: AccessView
    """The published method's view, read from its result sets."""
    exploratory: bool
    """False only when the request is the published view: its figures are the
    stored ones."""
    views_available: bool
    reason: str | None
    """Why views cannot be read here, in the reader's language; then ``groups`` are
    the published figures, whatever the request."""
    horizon_m: float
    """The search horizon: the largest threshold a view can ask for, and what a
    median of ``None`` is beyond."""
    area_files: list[AreaFile]
    """The custom-area files a unit can name."""
    groups: list[AccessViewGroup]


@lru_cache(maxsize=4)
def _inputs(project_id: UUID, data_preparation: str) -> RunScopedInputCache:
    """The canonical reads of a project's views, kept while its data preparation is
    the published one: a reader moving the threshold pays only the scoring and the
    weighting. A new data preparation is a new key.

    ponytail: four projects' grids in memory (a London grid is ~100 MB); a size-
    aware bound when more readers browse views of more cities at once."""
    return RunScopedInputCache()


def _request_view(
    published: AccessView,
    threshold_m: int | None,
    scoring: Scoring | None,
    slope: float | None,
    statistic: Statistic | None,
) -> AccessView:
    """The view the query asks for, each parameter left out the published one's. A
    binary view has no slope; a soft one without a slope takes the published one's,
    or the scoring's default."""
    scoring = scoring or published.scoring
    if scoring == "binary":
        slope = None
    elif slope is None:
        slope = published.slope or AccessScoreParams().slope
    return AccessView(
        threshold_m=published.threshold_m if threshold_m is None else threshold_m,
        scoring=scoring,
        slope=slope,
        statistic=statistic or published.statistic,
    )


@router.get(
    "/{project_id}/access/{key}/view",
    status_code=status.HTTP_200_OK,
    responses=problem_responses(409, 422),
)
async def get_access_view(
    project_id: UUID,
    key: str,
    request: Request,
    locale: LocaleDep,
    unit: Annotated[
        str,
        Query(
            pattern=r"^(region|area:.+)$",
            description="``region``, or ``area:<file_id>`` for the custom areas of "
            "one file (its source id).",
        ),
    ] = "region",
    threshold_m: Annotated[int | None, Query()] = None,
    scoring: Annotated[Scoring | None, Query()] = None,
    slope: Annotated[float | None, Query()] = None,
    statistic: Annotated[Statistic | None, Query()] = None,
) -> AccessViewResponse:
    """The access to ``key`` (a destination: ``bar``, ``pt_any``, ...) per region or
    per custom area of one file, under the threshold, scoring and statistic asked
    for: the share of people within reach, or the population-weighted median
    walking distance. A parameter left out is the published method's, read from the
    published result sets. ``exploratory`` is false only for the published view,
    whose figures are the stored ones.

    Under a methodology that scores the grid from more than the representative
    point (``legacy_v4_16``, ``v1``) views cannot be read: ``views_available`` is
    false, ``reason`` says why, and ``groups`` hold the published figures.

    - 400 ``request_validation_failed`` for a threshold under 50 m or a bad unit.
    - 404 ``not_found`` for an unknown project, destination or area file.
    - 409 ``precondition_failed`` before the analysis has published ``key``'s access.
    - 422 for a threshold beyond the search horizon (named in the detail).
    """
    ensure_project_readable(request, project_id)
    if not (
        access_share_slug(key) in indicator_registry
        and grid_distance_slug(key) in indicator_registry
    ):
        raise NotFoundError("unknown destination", context={"key": key})
    built = published_snapshot(get_control_plane(request), project_id)
    if built is None:
        raise PreconditionFailedError(
            "the project has no published analysis yet",
            context={"project_id": str(project_id)},
        )
    config = project_config_from_stored_json(built[1].config_json)
    network_mode = config.street_network.profile
    area_name = config.custom_areas.original_filename if config.custom_areas else None
    # The squares, people and shares change only with a data preparation.
    cache = _inputs(project_id, built[0].output.phase_run_id)
    area_file = unit.removeprefix("area:") if unit != "region" else None
    slug = (
        access_share_slug(key)
        if area_file is None
        else area_slug(access_share_slug(key))
    )

    def _read() -> AccessViewResponse:
        backend = open_project_backend_or_404(request, project_id)
        sets = backend.indicator_result.current_succeeded_sets_by_slug(
            network_mode=network_mode
        )
        if slug not in sets:
            raise PreconditionFailedError(
                f"no published {slug!r}: run the analysis",
                context={"project_id": str(project_id), "indicator_slug": slug},
            )
        published = published_view(backend, key, network_mode=network_mode)
        available, _ = views_available(methodology_of(sets[slug]))
        groups = _groups(backend, area_file)
        horizon = search_horizon(backend, key, network_mode=network_mode)
        area_files = [
            AreaFile(source_id=source_id, name=area_name)
            for source_id in sorted(
                {
                    str(row.source_id)
                    for row in backend.feature.list_current_features(
                        feature_type_slug="custom_area"
                    )
                }
            )
        ]
        view = _request_view(published, threshold_m, scoring, slope, statistic)
        if not available:
            values = result_set_values(backend, sets[slug], include_nulls=True)
            return _answer(
                published, values, groups, horizon, area_files, available=False
            )
        is_published = view == published
        try:
            if area_file is None:
                values = region_view(
                    backend,
                    key,
                    view,
                    network_mode=network_mode,
                    published=is_published,
                    input_cache=cache,
                )
            else:
                values = area_view(
                    backend,
                    key,
                    area_file,
                    view,
                    network_mode=network_mode,
                    published=is_published,
                    input_cache=cache,
                )
        except BeyondHorizonError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        return _answer(
            published,
            values,
            groups,
            horizon,
            area_files,
            exploratory=not is_published,
        )

    def _answer(
        published: AccessView,
        values: dict[FeatureId, float | None],
        groups: dict[FeatureId, str | None],
        horizon: float,
        area_files: list[AreaFile],
        *,
        exploratory: bool = False,
        available: bool = True,
    ) -> AccessViewResponse:
        return AccessViewResponse(
            key=key,
            unit=unit,
            published=published,
            exploratory=exploratory,
            views_available=available,
            reason=(
                None
                if available
                else translate(locale, VIEWS_UNAVAILABLE_KEY, VIEWS_UNAVAILABLE_REASON)
            ),
            horizon_m=horizon,
            area_files=area_files,
            groups=[
                AccessViewGroup(feature_id=fid, name=name, value=values.get(fid))
                for fid, name in groups.items()
                if fid in values
            ],
        )

    return await get_db_gate(request).run(_read, label="access:view")


def _groups(backend: Any, area_file: str | None) -> dict[FeatureId, str | None]:
    """The groups a view is read for, with their names: the regions in the reporting
    scope (as the city summary's), or the areas of one file (404 for none)."""
    if area_file is None:
        scope = reporting_scope_feature_ids(backend, "region")
        return {
            row.id: row.name
            for row in backend.feature.list_current_features(feature_type_slug="region")
            if scope is None or row.id in scope
        }
    areas = {
        row.id: row.name
        for row in backend.feature.list_current_features(
            feature_type_slug="custom_area"
        )
        if str(row.source_id) == area_file
    }
    if not areas:
        raise NotFoundError("no custom-area file", context={"file_id": area_file})
    return areas


__all__ = ["router"]
