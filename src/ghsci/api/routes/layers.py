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
from pydantic import ValidationError

from ghsci.api.etag import etagged_json
from ghsci.api.layer_registry import LAYER_REGISTRY
from ghsci.api.layers_service import (
    DEFAULT_FEATURE_CAP,
    DataState,
    LastRun,
    LayersManifestResponse,
    build_layers_manifest,
    feature_collection,
)
from ghsci.catalog.resolution import hash_project_config
from ghsci.settings import ProjectConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, ScenarioId

router = APIRouter(prefix="/api/v1/projects", tags=["layers"])

_LAYERS_CACHE_CONTROL = "private, max-age=0, must-revalidate"


def _open_project_backend(request: Request, project_id: UUID) -> Any:
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    backend.project_config.get_project(pid)  # 404 (UnknownProjectError) if absent
    return backend.open_project_backend(pid)


def _apply_in_flight_run(request: Request, project_id: UUID) -> Any:
    """The in-flight (pending/running) apply ``RunRow`` for the project, or
    ``None`` — the worker owns the project DB exclusively (DuckDB single-writer),
    so the API must not open it while this is set."""
    backend = request.app.state.backend
    return backend.run.find_in_flight(ProjectId(project_id), None)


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


def _last_run_payload(row: Any) -> LastRun:
    return LastRun(run_id=str(row.id), status=row.status, error=row.error)


def _snapshot_hash(backend: Any, snapshot_id: Any) -> str:
    return backend.project_config.get_snapshot(snapshot_id).config_hash


def _built_hash(backend: Any, project_id: ProjectId) -> str | None:
    """``config_hash`` of the config that produced the live data — the latest
    succeeded/partial run's snapshot. ``None`` when nothing has been built."""
    succeeded = backend.run.latest_succeeded(project_id)
    if succeeded is None:
        return None
    return _snapshot_hash(backend, succeeded.config_snapshot_id)


def _current_config_hash(
    backend: Any, project_id: ProjectId, built_hash: str | None
) -> str | None:
    """Hash of the user's *current intent*. The draft is permissive, so it must
    validate into a full ``ProjectConfig`` before it can be hashed the same way
    the snapshot was (``model_dump_json(by_alias=True)`` → SHA-256). No draft →
    there is no pending edit, so the current intent is whatever built the live
    data. Returns ``None`` when the draft can't be applied (missing/invalid)."""
    draft = backend.project_config.get_draft(project_id)
    if draft is None:
        return built_hash
    try:
        config = ProjectConfig.model_validate(draft)
    except ValidationError:
        return None
    _, digest = hash_project_config(config)
    return digest


def _freshness(
    backend: Any, project_id: ProjectId
) -> tuple[DataState, str | None, LastRun | None]:
    """Decide map freshness from run history + config hashes alone (no
    project-DB read). The single source of truth for ``data_state`` — the client
    just renders it and auto-builds only on ``empty``/``stale``. By construction
    it can't loop: once a run exists for the current config, the state leaves
    {empty, stale} (→ building/fresh/failed)."""
    built_hash = _built_hash(backend, project_id)
    current_hash = _current_config_hash(backend, project_id, built_hash)
    runs = backend.run.list_for_project(project_id, limit=1)
    latest = runs[0] if runs else None
    last_run = _last_run_payload(latest) if latest is not None else None

    state: DataState
    if current_hash is None:
        state = "incomplete"
    elif current_hash == built_hash:
        state = "fresh"
    elif (
        latest is not None
        and latest.status in ("failed", "cancelled")
        and _snapshot_hash(backend, latest.config_snapshot_id) == current_hash
    ):
        # We already tried the current config and it failed — surface the failure
        # instead of auto-rebuilding in a loop.
        state = "failed"
    else:
        state = "stale" if built_hash is not None else "empty"
    return state, built_hash, last_run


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
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    in_flight = _apply_in_flight_run(request, project_id)
    if in_flight is not None:
        # Worker owns the project DB — don't open it. Report "building" and carry
        # the in-flight run (for live progress) + the prior build's hash as the
        # version. The UI polls this until it clears, then layers appear.
        manifest = LayersManifestResponse(
            project_id=str(project_id),
            scenario_id=str(scenario_id) if scenario_id is not None else None,
            version=_built_hash(backend, pid),
            has_data=False,
            layers=[],
            pipeline_running=True,
            data_state="building",
            last_run=_last_run_payload(in_flight),
        )
        return etagged_json(
            manifest.model_dump(mode="json"),
            request,
            cache_control=_LAYERS_CACHE_CONTROL,
        )
    project_backend = _open_project_backend(request, project_id)
    data_state, version, last_run = _freshness(backend, pid)
    manifest = build_layers_manifest(
        project_backend,
        project_id=pid,
        scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
        version=version,
        data_state=data_state,
        last_run=last_run,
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
    if _apply_in_flight_run(request, project_id) is not None:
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
    if _apply_in_flight_run(request, project_id) is not None:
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
