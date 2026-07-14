"""Explore-map layer endpoints: manifest + per-layer GeoJSON.

- ``GET /api/v1/projects/{id}/layers`` — manifest (per-layer transport + style +
  counts; data-readiness signal).
- ``GET /api/v1/projects/{id}/layers/{type_slug}/geojson`` — a GeoJSON
  FeatureCollection for a ``geojson``-transport layer.

``async def`` endpoints: every DuckDB read runs through the app-owned DB
execution gate (``get_db_gate``), off the event loop and bounded, so a busy
analysis run can't wedge or starve these reads.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import ValidationError

from ghsci.api.analysis_state import AnalysisStateService, AnalysisStatus
from ghsci.api.dependencies import get_db_gate
from ghsci.api.errors import PipelineRunningError
from ghsci.api.etag import etagged_json
from ghsci.api.layer_registry import LAYER_REGISTRY
from ghsci.api.layers_service import (
    DEFAULT_FEATURE_CAP,
    LastRun,
    LayersManifestResponse,
    build_layers_manifest,
    feature_collection,
    manifest_cache_version,
)
from ghsci.api.project_db import (
    in_flight_run,
    open_project_backend_or_404,
    project_db_locked,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import GlobalBackend

router = APIRouter(prefix="/api/v1/projects", tags=["layers"])

_log = logging.getLogger(__name__)

_LAYERS_CACHE_CONTROL = "private, max-age=0, must-revalidate"


def _last_run_payload(row: Any) -> LastRun:
    return LastRun(run_id=str(row.id), status=row.status, error=row.error)


def _cache_shape_ok(cached: dict[str, Any]) -> bool:
    """Secondary self-healing guard: a cached blob is only served if it still
    validates against the CURRENT ``LayersManifestResponse`` schema. The PRIMARY
    invalidation is the schema fingerprint in the cache version
    (`manifest_cache_version`), which proactively rebuilds on any structural change —
    including ADDED optional fields, which this validate-on-read can't catch (a
    missing optional defaults to None and passes). This stays as a cheap backstop for
    a genuinely malformed stored blob (the run-state fields are overwritten per
    response, so validating the stored blob as-is is sufficient)."""
    try:
        LayersManifestResponse.model_validate(cached)
        return True
    except ValidationError:
        return False


def _snapshot_hash(backend: GlobalBackend, snapshot_id: Any) -> str:
    return str(backend.project_config.get_snapshot(snapshot_id).config_hash)


def _built_hash(backend: GlobalBackend, project_id: ProjectId) -> str | None:
    """``config_hash`` of the config that produced the live data — the latest
    succeeded/partial **ingest** (kind=apply) run's snapshot. ``None`` when
    nothing has been built. Indicator/report runs don't ingest layers, so
    they never count as "the build"."""
    succeeded = AnalysisStateService(backend).latest_current_ingestion(
        project_id, fingerprint=None
    )
    if succeeded is None:
        return None
    return _snapshot_hash(backend, succeeded.config_snapshot_id)


def _analysis_data_state(
    backend: GlobalBackend, project_id: ProjectId
) -> tuple[AnalysisStatus, str | None, LastRun | None]:
    """The manifest ``data_state`` IS the ``map_layers`` component of Analysis
    State — one freshness vocabulary across the app, no synonym translation."""
    built_hash = _built_hash(backend, project_id)
    analysis_state = AnalysisStateService(backend).get_state(project_id)
    latest = None
    for row in backend.run.list_for_project(project_id, limit=50):
        if row.kind in ("apply", "partial_apply"):
            latest = row
            break
    last_run = _last_run_payload(latest) if latest is not None else None
    return analysis_state.map_layers.status, built_hash, last_run


@router.get(
    "/{project_id}/layers",
    status_code=status.HTTP_200_OK,
    response_model=LayersManifestResponse,
)
async def get_layers_manifest(
    project_id: UUID,
    request: Request,
    scenario_id: Annotated[UUID | None, Query()] = None,
) -> Response:
    def _build() -> Response:
        backend = request.app.state.backend
        pid = ProjectId(project_id)
        in_flight = in_flight_run(request, project_id)

        # An APPLY (ingest) in flight = the map is being rebuilt: don't open the
        # locked project DB; report "building" + the in-flight run for live progress.
        # A non-ingest run (indicator_only/report_only) also locks the DB but does
        # NOT rebuild the map — it's handled below as compute_running, NOT building.
        if in_flight is not None and in_flight.kind in ("apply", "partial_apply"):
            built = _built_hash(backend, pid)
            manifest = LayersManifestResponse(
                project_id=str(project_id),
                scenario_id=str(scenario_id) if scenario_id is not None else None,
                version=manifest_cache_version(built) if built is not None else None,
                has_data=False,
                layers=[],
                pipeline_running=True,
                data_state="running",
                last_run=_last_run_payload(in_flight),
            )
            return etagged_json(
                manifest.model_dump(mode="json"),
                request,
                cache_control=_LAYERS_CACHE_CONTROL,
            )

        # No apply rebuilding the map. A non-ingest run may still hold the project DB
        # (compute_running). Freshness is decided from the global DB alone (lock-free).
        compute_running = in_flight is not None
        data_state, built_hash, last_run = _analysis_data_state(backend, pid)
        # The exposed + cache version folds the manifest STRUCTURE fingerprint into the
        # data version, so a manifest-shape change (e.g. adding choropleth_stats)
        # invalidates stale cached rows even when the config — and thus config_hash — is
        # unchanged. Analysis State owns the data-state verdict.
        version = manifest_cache_version(built_hash) if built_hash is not None else None
        last_run_json = (
            last_run.model_dump(mode="json") if last_run is not None else None
        )

        # Fast path — serve the MATERIALIZED manifest from the global DB without
        # opening the (possibly locked) per-project DB. Only for the baseline
        # scenario (the cache is keyed by build version, not scenario) and only when
        # the cached build matches the current one. The run-state fields are recomputed
        # fresh and overwrite whatever was stored at build time.
        if scenario_id is None and version is not None:
            cached = backend.project_layers_manifest.get(pid)
            if (
                cached is not None
                and cached.get("version") == version
                and _cache_shape_ok(cached)
            ):
                payload = {
                    **cached,
                    "data_state": data_state,
                    "last_run": last_run_json,
                    "pipeline_running": False,
                    "compute_running": compute_running,
                }
                return etagged_json(
                    payload, request, cache_control=_LAYERS_CACHE_CONTROL
                )
            # Cache MISS — this forces the slow (~15-25s) per-project rebuild that
            # holds _GLOBAL_LOCK and slows every concurrent request. Log why, so a
            # perpetual miss (the manifest should serve from cache after the first
            # build) is diagnosable in production instead of silently rebuilding.
            miss_reason = (
                "no_row"
                if cached is None
                else "version_mismatch"
                if cached.get("version") != version
                else "shape_invalid"
            )
            _log.info(
                "layers manifest cache MISS (%s) for project %s version %s — rebuilding",
                miss_reason,
                pid,
                version,
                extra={"cached_version": (cached or {}).get("version")},
            )

        # Cache miss/stale AND a SUBPROCESS holds the project DB — we can't open it to
        # rebuild now. Serve a minimal manifest flagged compute_running so the UI waits.
        # (An in-process compute does NOT lock the file, so it falls through and builds.)
        if project_db_locked(request, project_id):
            manifest = LayersManifestResponse(
                project_id=str(project_id),
                scenario_id=str(scenario_id) if scenario_id is not None else None,
                version=version,
                has_data=version is not None,
                layers=[],
                pipeline_running=False,
                compute_running=True,
                data_state=data_state,
                last_run=last_run,
            )
            return etagged_json(
                manifest.model_dump(mode="json"),
                request,
                cache_control=_LAYERS_CACHE_CONTROL,
            )

        # DB is readable (idle, or an in-process compute that shares the API connection
        # via MVCC) and the cache is stale/missing → build on demand, then backfill the
        # materialized cache for this build version (baseline scenario only) so later
        # reads serve from the global DB without a per-project open.
        project_backend = open_project_backend_or_404(request, project_id)
        manifest = build_layers_manifest(
            project_backend,
            project_id=pid,
            scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
            version=version,
            data_state=data_state,
            last_run=last_run,
        )
        if scenario_id is None and version is not None:
            # Cache the run-state-NEUTRAL manifest (compute_running stays its default
            # False); the live run-state flag is overlaid per-response below.
            backend.project_layers_manifest.put(
                project_id=pid,
                version=version,
                manifest_json=manifest.model_dump(mode="json"),
            )
        payload = manifest.model_dump(mode="json")
        # An in-process compute is readable (so we built here) but still in flight —
        # surface it so the UI's badge/notice match the cache-hit path.
        payload["compute_running"] = compute_running
        return etagged_json(
            payload,
            request,
            cache_control=_LAYERS_CACHE_CONTROL,
        )

    return await get_db_gate(request).run(_build, label="layers:manifest")


@router.get("/{project_id}/layers/{type_slug}/geojson", status_code=status.HTTP_200_OK)
async def get_layer_geojson(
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
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    cap = int(limit) if limit is not None else DEFAULT_FEATURE_CAP
    # A choropleth layer (e.g. grid_cell coloured by population_total) carries its
    # observation value as a per-feature property so the frontend can build a
    # data-driven ramp + matching legend; flat-fill layers request none.
    choropleth_attr = LAYER_REGISTRY[type_slug].choropleth_attribute

    def _read() -> Any:
        project_backend = open_project_backend_or_404(request, project_id)
        # Fetch cap+1 so the response can flag truncation honestly.
        return project_backend.feature.list_current_features_geojson(
            feature_type_slug=type_slug,
            scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
            limit=cap + 1,
            include_observations=[choropleth_attr] if choropleth_attr else None,
        )

    rows = await get_db_gate(request).run(_read, label="layers:geojson")
    payload = feature_collection(rows, cap=cap).model_dump(mode="json")
    return etagged_json(payload, request, cache_control=_LAYERS_CACHE_CONTROL)


_MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"
_TILE_CACHE_CONTROL = "private, max-age=60"


@router.get(
    "/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt",
    status_code=status.HTTP_200_OK,
)
async def get_layer_tile(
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
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    # A choropleth layer (e.g. grid_cell by population_total) bakes its observation
    # value into each tile feature so the client colours by it at any zoom — the
    # MVT counterpart of the geojson path's include_observations.
    choropleth_attr = LAYER_REGISTRY[type_slug].choropleth_attribute

    def _read() -> Any:
        project_backend = open_project_backend_or_404(request, project_id)
        return project_backend.feature.read_layer_tile(
            type_slug=type_slug,
            z=z,
            x=x,
            y=y,
            scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
            include_observation=choropleth_attr,
        )

    tile = await get_db_gate(request).run(_read, label="layers:tile")
    if tile is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return Response(
        content=tile,
        media_type=_MVT_MEDIA_TYPE,
        headers={"Cache-Control": _TILE_CACHE_CONTROL},
    )


__all__ = ["router"]
