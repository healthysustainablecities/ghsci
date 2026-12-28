"""``GET /api/v1/projects/{project_id}/access/{key}/view`` — an access view: the
walking distance to ``key`` read at the reader's threshold, scoring and statistic,
per region or per custom area of one file (``ghsci.indicators.access_views``).

Computed per request and never stored as an indicator; the squares' share at the
view's threshold is a value raster written once and kept (``view_raster_key``). The
route alone decides whether the request
is the published method: the view it builds from the query (a parameter left out is
the published one's) equals the published view. Only then is it read as published
and answered with ``exploratory: false``; a client cannot say so itself.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.attribution import published_generation
from ghsci.api.class_counts import cell_class_counts, checked_breaks
from ghsci.api.dependencies import get_control_plane, get_db_gate
from ghsci.api.openapi import problem_responses
from ghsci.api.project_db import ensure_project_readable, open_project_backend_or_404
from ghsci.api.vocabulary import LocaleDep, translate
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators.access_views import (
    AccessView,
    BeyondHorizonError,
    area_view,
    published_view,
    region_view,
    scored_key,
    search_horizon,
    square_values,
)
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.custom_areas import area_slug
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    destination_names,
)
from ghsci.indicators.registry import indicator_registry
from ghsci.launch.run_launcher import resolve_paths
from ghsci.orchestration.rasters import past_search, view_raster_key
from ghsci.spatial.reporting_scope import reporting_scope_feature_ids
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import FeatureId, ProjectId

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


class AccessViewClasses(BaseModel):
    """The squares and residents in each class of the view's map, for its legend."""

    model_config = ConfigDict(extra="forbid")

    breaks: list[float]
    """The breaks counted at, as asked: ``len(breaks) + 1`` classes, low to high."""
    cells: list[int]
    """Squares in each class. A value at a break is in the class above it; a median
    walk past the search is in the last class."""
    population: list[float] | None
    """The residents of each class's squares; ``None`` with no population."""


class AccessViewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    destination: str
    """The destination in the reader's language, after "the nearest" ("bar")."""
    destination_indefinite: str
    """The same with its article, after "within 500 m of" ("a bar")."""
    unit: str
    published: AccessView
    """The published method's view, read from its result sets."""
    exploratory: bool
    """False only when the request is the published view: its figures are the
    stored ones."""
    horizon_m: float
    """The search horizon: the largest threshold a view can ask for, and what a
    median of ``None`` is beyond."""
    area_files: list[AreaFile]
    """The custom-area files a unit can name."""
    groups: list[AccessViewGroup]
    raster_key: str | None
    """The key of the squares' share at the view's threshold and scoring, served by
    the raster routes (``/rasters/{key}.json``); ``None`` for an area file's view."""
    distance_raster_key: str | None
    """The key of the squares' median walking distance, in metres, over all their
    street points, one that reaches nothing counting as the farthest; no value where
    it is past the search. ``None`` for an area file's view, and with no such square."""
    no_result_raster_key: str | None
    """The key of the squares whose median walking distance is past the search
    (value ``1.0``, no value elsewhere). ``None`` for an area file's view, and with no
    such square."""
    classes: AccessViewClasses | None
    """The view's squares counted at ``breaks``; ``None`` when none were given."""


@lru_cache(maxsize=4)
def _inputs(
    project_id: UUID, data_preparation: str, results_version: str | None
) -> RunScopedInputCache:
    """The canonical reads of a project's views, kept while its data preparation and
    its results are the published ones: a reader moving the threshold pays only the
    scoring and the weighting. Either published anew is a new key: an entry never
    holds more than one run's results, and the least recently used one goes.

    ponytail: four grids in memory, a project's last runs among them (a London grid
    is ~100 MB); a size-aware bound when more readers browse views of more cities
    at once."""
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
    breaks: Annotated[
        list[float] | None,
        Query(
            description="Count the view's squares and their residents in the classes "
            "these limits divide them into (repeat the parameter, low to high). "
            "``unit=region`` only.",
        ),
    ] = None,
) -> AccessViewResponse:
    """The access to ``key`` (a destination: ``bar``, ``pt_any``, ...) per region or
    per custom area of one file, under the threshold, scoring and statistic asked
    for: the share of people within reach, or the population-weighted median
    walking distance. A parameter left out is the published method's, read from the
    published result sets. ``exploratory`` is false only for the published view,
    whose figures are the stored ones.

    - 400 ``request_validation_failed`` for a threshold under 50 m or a bad unit.
    - 404 ``not_found`` for an unknown project, destination or area file.
    - 409 ``precondition_failed`` before the analysis has published ``key``'s access,
      or when the published snapshot holds no per-point distances.
    - 422 for a threshold that is not a multiple of 50 m, or beyond the search
      horizon (named in the detail); for ``breaks`` that are not finite, strictly
      increasing and few, or given with an area file.
    """
    if breaks is not None:
        checked_breaks(breaks)
        if unit != "region":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="breaks is supported only for unit=region",
            )
    ensure_project_readable(request, project_id)
    if access_share_slug(scored_key(key)) not in indicator_registry:
        raise NotFoundError("unknown destination", context={"key": key})

    def _read() -> AccessViewResponse:
        built = published_generation(request, project_id)
        if built is None:
            raise PreconditionFailedError(
                "the project has no published analysis yet",
                context={"project_id": str(project_id)},
            )
        # The points, squares, people and shares change only with a data preparation.
        generation, config = built
        network_mode = config.street_network.profile
        area_name = (
            config.custom_areas.original_filename if config.custom_areas else None
        )
        results = get_control_plane(request).phase_output.get_current(
            str(project_id), "", "indicator_computation"
        )
        cache = _inputs(
            project_id, generation, results.current_output_id if results else None
        )
        area_file = unit.removeprefix("area:") if unit != "region" else None
        share = access_share_slug(scored_key(key))
        slug = share if area_file is None else area_slug(share)

        per_point = _per_point_file(request, project_id, generation)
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
        # A client's threshold only: the published one is any per-slug override.
        if threshold_m is not None and (threshold_m % 50 or threshold_m > horizon):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"the threshold must be a multiple of 50 m up to the search "
                f"horizon, {horizon:g} m",
            )
        is_published = view == published
        try:
            if area_file is None:
                values = region_view(
                    backend,
                    key,
                    view,
                    network_mode=network_mode,
                    per_point=per_point,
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
                    per_point=per_point,
                    published=is_published,
                    input_cache=cache,
                )
        except BeyondHorizonError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        raster_key = distance_key = no_result_key = None
        if area_file is None:
            shares = view.model_copy(update={"statistic": "share_within"})
            root = resolve_paths(request, ProjectId(project_id)).artifact_root

            def raster(kind: Literal["distance", "no_result"] | None) -> str | None:
                return view_raster_key(
                    backend,
                    root,
                    key,
                    shares,
                    network_mode=network_mode,
                    per_point=per_point,
                    published=shares == published,
                    input_cache=cache,
                    raster=kind,
                )

            raster_key = raster(None)
            distance_key = raster("distance")
            no_result_key = raster("no_result")
        classes = None
        if breaks is not None:
            squares = square_values(
                backend,
                key,
                view,
                network_mode=network_mode,
                per_point=per_point,
                published=is_published,
                input_cache=cache,
            )
            scope = reporting_scope_feature_ids(backend, "grid_cell")
            if view.statistic == "median_distance":
                squares = {
                    fid: math.inf if past_search(value, horizon) else value
                    for fid, value in squares.items()
                }
            cells, population = cell_class_counts(
                backend,
                {
                    fid: value
                    for fid, value in squares.items()
                    if value is not None and (scope is None or fid in scope)
                },
                breaks,
            )
            classes = AccessViewClasses(
                breaks=breaks, cells=cells, population=population
            )
        noun, indefinite = destination_names(key)
        return AccessViewResponse(
            key=key,
            destination=translate(locale, f"destination.{key}.noun", noun),
            destination_indefinite=translate(
                locale, f"destination.{key}.indefinite", indefinite
            ),
            unit=unit,
            published=published,
            exploratory=not is_published,
            horizon_m=horizon,
            area_files=area_files,
            groups=[
                AccessViewGroup(feature_id=fid, name=name, value=values.get(fid))
                for fid, name in groups.items()
                if fid in values
            ],
            raster_key=raster_key,
            distance_raster_key=distance_key,
            no_result_raster_key=no_result_key,
            classes=classes,
        )

    return await get_db_gate(request).run(_read, label="access:view")


def _per_point_file(request: Request, project_id: UUID, generation: str) -> Path:
    """The published generation snapshot's per-point file, where the sample-point
    distances are stored; 409 when it has none."""
    from ghsci.analytics.snapshots import (
        SnapshotNotFoundError,
        open_generation_snapshot,
    )
    from ghsci.api.legacy_export import per_point_unavailable
    from ghsci.spatial.snapshots import SAMPLE_POINT_RESULTS_NAME

    try:
        snapshot = open_generation_snapshot(
            resolve_paths(request, ProjectId(project_id)).artifact_root, generation
        )
    except SnapshotNotFoundError as exc:
        raise PreconditionFailedError(
            f"no published snapshot: {exc}", context={"project_id": str(project_id)}
        ) from exc
    reason = per_point_unavailable(snapshot)
    if reason is not None:
        raise PreconditionFailedError(
            f"no per-point results: {reason}",
            context={"project_id": str(project_id)},
        )
    return snapshot.directory / SAMPLE_POINT_RESULTS_NAME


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
