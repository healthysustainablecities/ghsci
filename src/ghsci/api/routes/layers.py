"""Explore-map layer endpoints: manifest + per-layer GeoJSON.

- ``GET /api/v1/projects/{id}/layers`` — manifest (per-layer transport + style +
  counts; data-readiness signal).
- ``GET /api/v1/projects/{id}/layers/{type_slug}/geojson`` — a GeoJSON
  FeatureCollection for a ``geojson``-transport layer.

Both are sync ``def`` endpoints: FastAPI runs them in its threadpool, so the
DuckDB reads don't block the event loop (matching ``regions.get_current_region``).
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status

from ghsci.api.etag import etagged_json
from ghsci.api.layer_registry import LAYER_REGISTRY
from ghsci.api.layers_service import (
    DEFAULT_FEATURE_CAP,
    LayersManifestResponse,
    build_layers_manifest,
    feature_collection,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, ScenarioId

router = APIRouter(prefix="/api/v1/projects", tags=["layers"])

_LAYERS_CACHE_CONTROL = "private, max-age=0, must-revalidate"


def _open_project_backend(request: Request, project_id: UUID) -> Any:
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    backend.project_config.get_project(pid)  # 404 (UnknownProjectError) if absent
    return backend.open_project_backend(pid)


def _apply_in_flight(request: Request, project_id: UUID) -> bool:
    """True when an apply is running for the project — the worker owns the
    project DB exclusively (DuckDB single-writer), so the API must not open it.
    """
    backend = request.app.state.backend
    return backend.run.find_in_flight(ProjectId(project_id), None) is not None


def _pipeline_running_409(project_id: UUID) -> Response:
    """RFC 9457 problem for read routes that need the project DB while a worker
    holds it. The manifest route returns 200 + ``pipeline_running`` instead."""
    body = json.dumps(
        {
            "type": "https://docs.ghsci.org/errors/pipeline_running",
            "title": "Pipeline running",
            "status": 409,
            "detail": (
                f"an apply is in progress for project {project_id}; "
                "layers are unavailable until it completes"
            ),
            "code": "pipeline_running",
            "context": {"project_id": str(project_id)},
        }
    ).encode("utf-8")
    return Response(
        content=body,
        status_code=status.HTTP_409_CONFLICT,
        media_type="application/problem+json",
    )


@router.get(
    "/{project_id}/layers",
    status_code=status.HTTP_200_OK,
    response_model=LayersManifestResponse,
)
def get_layers_manifest(
    project_id: UUID,
    request: Request,
    scenario_id: Annotated[UUID | None, Query()] = None,
) -> Response:
    if _apply_in_flight(request, project_id):
        # Worker owns the project DB — don't open it. The UI polls this and
        # shows a "pipeline running" state until the apply completes.
        manifest = LayersManifestResponse(
            project_id=str(project_id),
            scenario_id=str(scenario_id) if scenario_id is not None else None,
            has_data=False,
            layers=[],
            pipeline_running=True,
        )
        return etagged_json(
            manifest.model_dump(mode="json"),
            request,
            cache_control=_LAYERS_CACHE_CONTROL,
        )
    project_backend = _open_project_backend(request, project_id)
    manifest = build_layers_manifest(
        project_backend,
        project_id=ProjectId(project_id),
        scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
    )
    return etagged_json(
        manifest.model_dump(mode="json"),
        request,
        cache_control=_LAYERS_CACHE_CONTROL,
    )


@router.get("/{project_id}/layers/{type_slug}/geojson", status_code=status.HTTP_200_OK)
def get_layer_geojson(
    project_id: UUID,
    type_slug: str,
    request: Request,
    scenario_id: Annotated[UUID | None, Query()] = None,
    limit: int | None = Query(default=None, ge=1),
) -> Response:
    if type_slug not in LAYER_REGISTRY:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    if _apply_in_flight(request, project_id):
        return _pipeline_running_409(project_id)
    project_backend = _open_project_backend(request, project_id)
    cap = int(limit) if limit is not None else DEFAULT_FEATURE_CAP
    # Fetch cap+1 so the response can flag truncation honestly.
    rows = project_backend.feature.list_current_features_geojson(
        feature_type_slug=type_slug,
        scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
        limit=cap + 1,
    )
    payload = feature_collection(rows, cap=cap).model_dump(mode="json")
    return etagged_json(payload, request, cache_control=_LAYERS_CACHE_CONTROL)


_MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"
_TILE_CACHE_CONTROL = "private, max-age=60"


@router.get(
    "/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt",
    status_code=status.HTTP_200_OK,
)
def get_layer_tile(
    project_id: UUID,
    type_slug: str,
    z: int,
    x: int,
    y: int,
    request: Request,
    scenario_id: Annotated[UUID | None, Query()] = None,
) -> Response:
    if type_slug not in LAYER_REGISTRY:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    if _apply_in_flight(request, project_id):
        return _pipeline_running_409(project_id)
    project_backend = _open_project_backend(request, project_id)
    tile = project_backend.feature.read_layer_tile(
        type_slug=type_slug,
        z=z,
        x=x,
        y=y,
        scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
    )
    if tile is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return Response(
        content=tile,
        media_type=_MVT_MEDIA_TYPE,
        headers={"Cache-Control": _TILE_CACHE_CONTROL},
    )


__all__ = ["router"]
