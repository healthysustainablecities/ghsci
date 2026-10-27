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

import hashlib
import json
import logging
import time
from typing import Annotated, Any
from uuid import UUID

import anyio
from fastapi import APIRouter, Query, Request, Response, status
from fastapi import Path as PathParameter
from pydantic import ValidationError
from starlette.responses import FileResponse

from ghsci.api.analysis_state import AnalysisStateService, AnalysisStatus
from ghsci.api.attribution import published_credits
from ghsci.api.bbox import BBoxDep
from ghsci.api.dependencies import get_db_gate
from ghsci.api.errors import (
    GridPyramidUnavailableError,
    IndicatorTileRequestError,
    PipelineRunningError,
    SupersededGenerationError,
    TileUnavailableError,
)
from ghsci.api.etag import etagged_json, not_modified
from ghsci.api.layer_registry import LAYER_REGISTRY, MAX_TILE_ZOOM
from ghsci.api.layers_service import (
    DEFAULT_FEATURE_CAP,
    LastRun,
    LayersManifestResponse,
    build_layers_manifest,
    feature_collection,
    tile_coverage_matches,
)
from ghsci.api.map_generation import (
    MapGeneration,
    generation_was_built,
    resolve_current_map_generation,
)
from ghsci.api.openapi import content, problem_responses
from ghsci.api.project_db import (
    executing_phase,
    open_project_backend_or_404,
    project_db_locked,
)
from ghsci.api.vocabulary import LocaleDep, localized_layer_names
from ghsci.launch.run_launcher import resolve_paths
from ghsci.spatial.grid_pyramid import current_grid_pyramid
from ghsci.spatial.pmtiles import (
    PYRAMID_LAYERS,
    PYRAMID_NATIVE_Z,
    REVISION_RE,
    archive_name,
    published_archives,
)
from ghsci.storage.errors import NotFoundError, TileReadTimeout
from ghsci.storage.ids import IndicatorResultSetId, ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.feature import TileIndicator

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


def _published_tile_archives(
    request: Request, project_id: ProjectId, generation: MapGeneration
) -> dict[str, str | None]:
    """Each layer's published PMTiles archive for this generation, as
    ``{type_slug: revision}`` (``None``: a plain geometry archive).

    Staged temps are hidden files (``.slug-<uuid>.pmtiles``) and are excluded —
    only a published archive counts.
    """
    return published_archives(
        resolve_paths(request, project_id).artifact_root
        / "tiles"
        / generation.data_generation
    )


def _cached_tile_coverage_ok(
    request: Request,
    project_id: ProjectId,
    generation: MapGeneration,
    cached: dict[str, Any],
) -> bool:
    """Reject a cached manifest that disagrees with the archives on disk.

    Tile archives are published one layer at a time by a build that OUTLIVES
    the data it was started for, so a manifest materialized mid-build freezes a
    partial view: a layer whose archive had not landed yet carries no
    ``pmtiles_url``, and because the cache is keyed only by build version, that
    row is then served for the life of the generation. The client silently
    falls back to the dynamic MVT route — regenerating whole-city tiles from
    DuckDB on every pan and zoom (observed on Rome: the street network alone).

    The disk is the authority the cache lacks, and reading it is a directory
    listing, so compare against it and rebuild when they differ. This also
    catches the reverse — an archive deleted under a manifest that still
    advertises it, which would otherwise 404 every tile — and a BAKED archive
    republished under the same generation: an indicator-only recompute keeps the
    build version, so only its new revision tells the cache it is stale.
    """
    return tile_coverage_matches(
        cached, _published_tile_archives(request, project_id, generation)
    )


def _analysis_data_state(
    backend: GlobalBackend, plane: Any, registry: Any, project_id: ProjectId
) -> tuple[AnalysisStatus, MapGeneration | None, LastRun | None]:
    """The manifest ``data_state`` IS the ``map_layers`` component of Analysis
    State — one freshness vocabulary across the app, no synonym translation."""
    built_generation = resolve_current_map_generation(backend, plane, project_id)
    analysis_state = AnalysisStateService(
        backend,
        workflow_outputs=plane.phase_output if plane is not None else None,
        workflow_repository=plane.workflow if plane is not None else None,
        phase_registry=registry,
    ).get_state(project_id)
    # ``last_run`` is the latest workflow's data-preparation phase — status and
    # error for the manifest's provenance line.
    latest = None
    if plane is not None:
        workflow = plane.workflow.find_active_workflow(
            str(project_id), ""
        ) or plane.workflow.get_latest_workflow(str(project_id), "")
        if workflow is not None:
            latest = next(
                (
                    phase
                    for phase in plane.workflow.list_phases(workflow.id)
                    if phase.phase_key == "data_preparation"
                ),
                None,
            )
    last_run = _last_run_payload(latest) if latest is not None else None
    return analysis_state.map_layers.status, built_generation, last_run


@router.get(
    "/{project_id}/layers",
    status_code=status.HTTP_200_OK,
    response_model=LayersManifestResponse,
)
async def get_layers_manifest(
    project_id: UUID,
    request: Request,
    locale: LocaleDep,
    scenario_id: Annotated[UUID | None, Query()] = None,
) -> Response:
    def respond(payload: dict[str, Any]) -> Response:
        # Layer names in the reader's language; the cached manifest stays English.
        payload["layers"] = localized_layer_names(payload["layers"], locale)
        return etagged_json(
            payload, request, cache_control=_LAYERS_CACHE_CONTROL, language=locale
        )

    def _build() -> Response:
        backend = request.app.state.backend
        plane = getattr(request.app.state, "control_plane", None)
        registry = getattr(request.app.state, "phase_registry", None)
        pid = ProjectId(project_id)
        executing = executing_phase(request, project_id)

        # A data-preparation phase in flight = the map is being rebuilt: don't
        # open the locked project DB; report "building" + the phase for live
        # progress. An indicator/report phase also holds the DB but does NOT
        # rebuild the map — it's handled below as compute_running, NOT building.
        if executing is not None and executing.phase_key == "data_preparation":
            built = resolve_current_map_generation(backend, plane, pid)
            last_run_payload = _last_run_payload(executing)
            # The PREVIOUS generation is still whole on disk — its tiles and files are
            # untouched until this phase publishes a new version — so serve it rather
            # than emptying the map for the length of a rebuild. This is the
            # materialized manifest from the GLOBAL db, the same lock-free read the
            # fast path below uses, so it never opens the locked project DB.
            #
            # Safe to show mid-replacement precisely because it is keyed by BUILD
            # VERSION: one coherent snapshot of one generation, replaced atomically.
            # (Contrast the indicator catalog, a per-slug frontier that would mix two
            # generations — that one is withheld while it is being replaced.)
            if scenario_id is None and built is not None:
                cached = backend.project_layers_manifest.get(pid)
                if (
                    cached is not None
                    and cached.get("version") == built.version
                    and _cache_shape_ok(cached)
                    and _cached_tile_coverage_ok(request, pid, built, cached)
                ):
                    return respond(
                        {
                            **cached,
                            "has_data": True,
                            "pipeline_running": True,
                            "compute_running": False,
                            "data_state": "running",
                            # A raw dict goes straight to JSON here — unlike the model
                            # construction below, it gets no pydantic serialization.
                            "last_run": last_run_payload.model_dump(mode="json"),
                        }
                    )
            # No prior build (or no cached manifest for it): nothing to show yet.
            manifest = LayersManifestResponse(
                project_id=str(project_id),
                scenario_id=str(scenario_id) if scenario_id is not None else None,
                version=built.version if built is not None else None,
                has_data=False,
                layers=[],
                pipeline_running=True,
                data_state="running",
                last_run=last_run_payload,
            )
            return respond(manifest.model_dump(mode="json"))

        # No rebuild in flight. An indicator/report phase may still hold the
        # project DB (compute_running). Freshness is lock-free (control plane).
        compute_running = executing is not None
        data_state, generation, last_run = _analysis_data_state(
            backend, plane, registry, pid
        )
        # The exposed + cache version folds the manifest STRUCTURE fingerprint into the
        # data version, so a manifest-shape change (e.g. adding choropleth_stats)
        # invalidates stale cached rows even when the config — and thus config_hash — is
        # unchanged. Analysis State owns the data-state verdict.
        version = generation.version if generation is not None else None
        last_run_json = (
            last_run.model_dump(mode="json") if last_run is not None else None
        )

        # Fast path — serve the MATERIALIZED manifest from the global DB without
        # opening the (possibly locked) per-project DB. Only for the baseline
        # scenario (the cache is keyed by build version, not scenario) and only when
        # the cached build matches the current one. The run-state fields are recomputed
        # fresh and overwrite whatever was stored at build time.
        # Guard on ``generation`` rather than ``version``: the two are the same
        # condition (``version`` is None exactly when ``generation`` is, and
        # ``MapGeneration.version`` is a non-optional str), but only this form
        # narrows ``generation`` for ``_cached_tile_coverage_ok`` below, which takes
        # a non-optional one.
        if scenario_id is None and generation is not None:
            cached = backend.project_layers_manifest.get(pid)
            if (
                cached is not None
                and cached.get("version") == version
                and _cache_shape_ok(cached)
                and _cached_tile_coverage_ok(request, pid, generation, cached)
            ):
                payload = {
                    **cached,
                    "data_state": data_state,
                    "last_run": last_run_json,
                    "pipeline_running": False,
                    "compute_running": compute_running,
                }
                return respond(payload)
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
                if not _cache_shape_ok(cached)
                else "tile_coverage_changed"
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
            return respond(manifest.model_dump(mode="json"))

        # DB is readable (idle, or an in-process compute that shares the API connection
        # via MVCC) and the cache is stale/missing → build on demand, then backfill the
        # materialized cache for this build version (baseline scenario only) so later
        # reads serve from the global DB without a per-project open.
        project_backend = open_project_backend_or_404(request, project_id)
        manifest = build_layers_manifest(
            project_backend,
            project_id=pid,
            scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
            generation=generation,
            data_state=data_state,
            last_run=last_run,
            tile_revisions=(
                _published_tile_archives(request, pid, generation)
                if generation is not None
                else None
            ),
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
        return respond(payload)

    return await get_db_gate(request).run(_build, label="layers:manifest")


@router.get(
    "/{project_id}/layers/{type_slug}/geojson",
    status_code=status.HTTP_200_OK,
    responses=problem_responses(409, 410),
)
async def get_layer_geojson(
    project_id: UUID,
    type_slug: str,
    request: Request,
    bbox: BBoxDep,
    scenario_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[
        int,
        Query(
            ge=1,
            le=DEFAULT_FEATURE_CAP,
            description="The most features drawn; past it the collection says "
            "`truncated`.",
        ),
    ] = DEFAULT_FEATURE_CAP,
    version: Annotated[str | None, Query(alias="v", max_length=128)] = None,
) -> Response:
    """One layer's current features, for drawing: at most ``limit``, and only
    those that intersect ``bbox`` when one is given. A feed, not a paged list:
    past ``limit`` it says ``truncated``, and a smaller box or the ``/export``
    download is the way to the rest."""
    if type_slug not in LAYER_REGISTRY:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    requested = MapGeneration.parse(version) if version is not None else None
    if version is not None and requested is None:
        raise NotFoundError(
            "unknown layer generation",
            context={"project_id": str(project_id), "requested_generation": version},
        )
    if requested is not None and scenario_id is None:
        await _require_current_generation(request, project_id, requested)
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
            bbox=bbox,
            limit=limit + 1,
            include_observations=[choropleth_attr] if choropleth_attr else None,
        )

    rows = await get_db_gate(request).run(_read, label="layers:geojson")
    payload = feature_collection(rows, cap=limit).model_dump(mode="json")
    return etagged_json(
        payload,
        request,
        cache_control=(
            _VERSIONED_TILE_CACHE_CONTROL
            if requested is not None and scenario_id is None
            else _LAYERS_CACHE_CONTROL
        ),
    )


@router.get(
    "/{project_id}/layers/{type_slug}/export",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={200: content("application/geo+json"), **problem_responses(409)},
)
async def export_layer(project_id: UUID, type_slug: str, request: Request) -> Response:
    """Download one input layer whole, as GeoJSON: every current feature, with the
    attribute the map colours it by (population on the grid). The ``/geojson``
    feed above is capped for drawing; this is the file a user takes away, so it
    carries the data's credits (``catalog.attribution``) in a top-level
    ``attribution`` member.

    - 404 ``not_found`` for an unknown layer or project.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    if type_slug not in LAYER_REGISTRY:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    choropleth_attr = LAYER_REGISTRY[type_slug].choropleth_attribute

    def _export() -> Response:
        # ponytail: built in memory like the indicator export; stream it if a
        # metro-scale street network ever makes this response too large.
        project_backend = open_project_backend_or_404(request, project_id)
        rows = project_backend.feature.list_current_features_geojson(
            feature_type_slug=type_slug,
            include_observations=[choropleth_attr] if choropleth_attr else None,
        )
        collection = feature_collection(rows, cap=len(rows)).model_dump(mode="json")
        # A foreign member (RFC 7946 §6.1): readers that do not know it skip it.
        collection["attribution"] = [
            c.model_dump(mode="json")
            for c in published_credits(request, project_id, project_backend)
        ]
        return Response(
            content=json.dumps(collection),
            media_type="application/geo+json",
            headers={
                "Content-Disposition": f'attachment; filename="{type_slug}.geojson"'
            },
        )

    return await get_db_gate(request).run(_export, label="layers:export")


_MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"
_TILE_CACHE_CONTROL = "private, max-age=60"
_VERSIONED_TILE_CACHE_CONTROL = "private, max-age=31536000, immutable"


def _tile_cache_key(
    *,
    project_id: UUID,
    generation: MapGeneration,
    type_slug: str,
    z: int,
    x: int,
    y: int,
    indicator: UUID | None = None,
) -> str:
    """Fixed-size cache key for one immutable baseline build tile.

    Takes a parsed ``MapGeneration``, never a raw query string: a key may only
    be minted from a version that has been validated, or an arbitrary ``?v=``
    would mint an arbitrary key and churn the cache at will.
    """
    # A result set never changes its values, so its id makes the key exact:
    # the generation alone does not move when indicators are recomputed.
    identity = (
        f"mvt-v2:{project_id}:{generation.version}:{type_slug}:{z}:{x}:{y}"
        f":{indicator or '-'}"
    )
    return hashlib.sha256(identity.encode()).hexdigest()


_CACHE_HIT_TIMING = 'cache;desc="hit"'


def _tile_response(
    tile: bytes | None, *, versioned: bool, timing: str | None = None
) -> Response:
    """The tile, with ``Server-Timing`` naming where its time went when it went
    anywhere: a cache hit, or the read's own execution time."""
    cache_control = _VERSIONED_TILE_CACHE_CONTROL if versioned else _TILE_CACHE_CONTROL
    headers = {"Cache-Control": cache_control}
    if timing is not None:
        headers["Server-Timing"] = timing
    if tile is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)
    return Response(content=tile, media_type=_MVT_MEDIA_TYPE, headers=headers)


@router.get(
    "/{project_id}/tile-archives/{type_slug}.pmtiles",
    status_code=status.HTTP_200_OK,
    response_class=FileResponse,
    responses={
        200: content("application/vnd.pmtiles", binary=True),
        206: content(
            "application/vnd.pmtiles",
            binary=True,
            description="The byte range a Range header asked for",
        ),
        304: {"description": "Unchanged since the client's ETag"},
    },
)
async def get_layer_pmtiles(
    project_id: UUID,
    type_slug: str,
    version: Annotated[str, Query(alias="v", max_length=128)],
    request: Request,
    revision: Annotated[str | None, Query(alias="r", max_length=64)] = None,
) -> Response:
    """Serve one immutable PMTiles archive with HTTP range support.

    A SUPERSEDED generation is served here deliberately, unlike on the dynamic
    route: the archive is a frozen artifact that already IS the bytes of the
    generation its path names, so a retained old archive can honour its own
    immutable URL. Retention is the file's existence — no archive, no answer.

    ``r`` names the archive's revision, a digest of what it was built from.
    Results recomputed under the same generation publish a new revision, never
    new bytes under an old URL; the previous revision stays for a client still
    holding the old manifest.
    """
    if type_slug not in LAYER_REGISTRY:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    requested = MapGeneration.parse(version)
    if requested is None:
        raise NotFoundError(
            "unknown tile generation",
            context={"project_id": str(project_id)},
        )
    # The revision becomes part of a file name: only a well-formed one may reach it.
    if revision is not None and not REVISION_RE.fullmatch(revision):
        raise NotFoundError(
            "unknown tile revision",
            context={"project_id": str(project_id)},
        )
    archive = (
        resolve_paths(request, ProjectId(project_id)).artifact_root
        / "tiles"
        / requested.data_generation
        / archive_name(type_slug, revision)
    )
    if not archive.is_file():
        raise NotFoundError(
            f"tile archive unavailable for layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    response = FileResponse(
        archive,
        # Stat now, so the ETag exists before If-None-Match is read.
        stat_result=archive.stat(),
        media_type="application/vnd.pmtiles",
        headers={
            "Cache-Control": _VERSIONED_TILE_CACHE_CONTROL,
            # PMTiles is internally compressed and must remain byte-addressable;
            # prevent outer gzip from changing Range offsets.
            "Content-Encoding": "identity",
        },
    )
    return not_modified(request, response.headers) or response


async def _require_current_generation(
    request: Request, project_id: UUID, requested: MapGeneration
) -> None:
    """Refuse to generate dynamic tile bytes under a version that isn't live.

    A dynamic tile is rendered from the CURRENT canonical tables, so honouring a
    stale ``?v=`` would publish one generation's data under another generation's
    one-year immutable URL — and mint a cache entry under a version the server
    never issued. ``410`` when the project really did build that generation (the
    client re-reads the layers manifest and retries against the live one),
    ``404`` when the version names no build of this project.
    """
    backend = request.app.state.backend
    plane = getattr(request.app.state, "control_plane", None)
    pid = ProjectId(project_id)

    def _check() -> None:
        current = resolve_current_map_generation(backend, plane, pid)
        if current == requested:
            return
        if generation_was_built(backend, plane, pid, requested):
            raise SupersededGenerationError(
                project_id=str(project_id),
                requested=requested.version,
                current=current.version if current is not None else None,
            )
        raise NotFoundError(
            "unknown tile generation",
            context={
                "project_id": str(project_id),
                "requested_generation": requested.version,
            },
        )

    await get_db_gate(request).run(_check, label="layers:tile-version")


def _tile_indicator(project_backend: Any, result_set_id: UUID) -> TileIndicator:
    """The result set a tile is asked to carry, checked as ``/values`` checks
    it: it must be this project's (404 otherwise), of the grid's grain, and
    finished. Its slug names the attribute; its aggregation method decides
    whether an overview block weighs members by population, as the bake does."""
    rs = project_backend.indicator_result.get_result_set(
        IndicatorResultSetId(result_set_id)
    )
    definition = project_backend.indicator_catalog.get(rs.indicator_slug)
    if definition.result_grain != "grid_cell":
        raise IndicatorTileRequestError(
            f"{rs.indicator_slug} is a {definition.result_grain} indicator, "
            "not a grid_cell one"
        )
    if rs.status != "succeeded":
        raise IndicatorTileRequestError(
            f"result set {result_set_id} is {rs.status}, not succeeded"
        )
    return TileIndicator(
        result_set_id=IndicatorResultSetId(result_set_id),
        slug=rs.indicator_slug,
        weighted=definition.aggregation_method == "weighted_mean",
    )


@router.get(
    "/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={
        200: content(_MVT_MEDIA_TYPE, binary=True),
        204: {"description": "No feature of the layer falls in this tile"},
        **problem_responses(409, 410, 422),
    },
)
async def get_layer_tile(
    project_id: UUID,
    type_slug: str,
    z: Annotated[int, PathParameter(ge=0, le=MAX_TILE_ZOOM)],
    x: Annotated[int, PathParameter(ge=0)],
    y: Annotated[int, PathParameter(ge=0)],
    request: Request,
    scenario_id: Annotated[UUID | None, Query()] = None,
    version: Annotated[str | None, Query(alias="v", max_length=128)] = None,
    indicator: Annotated[
        UUID | None,
        Query(
            description="An indicator result set whose values the grid tile carries, "
            "as an attribute named by its slug — the name the baked archive uses."
        ),
    ] = None,
) -> Response:
    if type_slug not in LAYER_REGISTRY:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    if indicator is not None and (type_slug != "grid_cell" or scenario_id is not None):
        raise IndicatorTileRequestError(
            "indicator values ride the baseline grid_cell tiles only",
        )
    # A versioned request is a claim about WHICH build's bytes are wanted, answered
    # with a year of immutability. Parse it before anything else — a malformed
    # version is 404 without touching a database.
    requested = MapGeneration.parse(version) if version is not None else None
    if version is not None and requested is None:
        raise NotFoundError(
            "unknown tile generation",
            context={"project_id": str(project_id), "requested_generation": version},
        )
    # Scenario overlays are mutable independently of the baseline build version,
    # so they intentionally bypass this cache. Baseline URLs emitted by the
    # manifest carry `v=<build-version>` and are immutable/cacheable.
    cache = request.app.state.map_tile_cache
    limiter = request.app.state.map_tile_cache_limiter
    cache_key: str | None = None
    if requested is not None and scenario_id is None:
        cache_key = _tile_cache_key(
            project_id=project_id,
            generation=requested,
            type_slug=type_slug,
            z=z,
            x=x,
            y=y,
            indicator=indicator,
        )
        # A HIT is bytes generated earlier under a version that passed validation
        # then — its own version — so serving it needs no revalidation. Only the
        # MISS path pays for the currency lookup, keeping it off the hot path.
        # Every cache call blocks on a file, so none runs on the event loop: a
        # write that evicts would hold every request this process is serving.
        cached = await anyio.to_thread.run_sync(cache.get, cache_key, limiter=limiter)
        if isinstance(cached, bytes):
            return _tile_response(
                cached or None, versioned=True, timing=_CACHE_HIT_TIMING
            )
        await _require_current_generation(request, project_id, requested)

    # Coordinates outside the XYZ pyramid are empty by definition. Reject them
    # before acquiring a DuckDB slot (and avoid extreme ST_TileEnvelope inputs).
    if x >= 2**z or y >= 2**z:
        return _tile_response(None, versioned=cache_key is not None)
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    # A choropleth layer (e.g. grid_cell by population_total) bakes its observation
    # value into each tile feature so the client colours by it at any zoom — the
    # MVT counterpart of the geojson path's include_observations.
    choropleth_attr = LAYER_REGISTRY[type_slug].choropleth_attribute
    # Half a Web-Mercator pixel: enough to remove invisible line vertices while
    # retaining viewport detail. Applied only to the network line artifact;
    # polygon boundaries and points stay exact.
    simplify_tolerance_m = (
        0.5 * 156_543.033_928_040_97 / (2**z) if type_slug == "network" else None
    )

    # An overview grid tile reads the stored block pyramid when the current grid
    # has one, instead of building its blocks from the cells.
    pyramid_read = (
        type_slug in PYRAMID_LAYERS and z < PYRAMID_NATIVE_Z and scenario_id is None
    )

    def _read() -> tuple[bytes | None, float]:
        started = time.perf_counter()
        project_backend = open_project_backend_or_404(request, project_id)
        tile_indicator = (
            _tile_indicator(project_backend, indicator)
            if indicator is not None
            else None
        )
        pyramid_key = (
            current_grid_pyramid(project_backend)
            if pyramid_read or tile_indicator is not None
            else None
        )
        if tile_indicator is not None and pyramid_key is None:
            raise GridPyramidUnavailableError(
                "the current grid has no stored block pyramid yet"
            )
        tile = project_backend.feature.read_layer_tile(
            type_slug=type_slug,
            z=z,
            x=x,
            y=y,
            scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
            simplify_tolerance_m=simplify_tolerance_m,
            include_observation=choropleth_attr,
            pyramid_key=pyramid_key,
            indicator=tile_indicator,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        return (bytes(tile) if tile is not None else None), elapsed_ms

    async def _read_gated() -> tuple[bytes | None, float]:
        try:
            return await get_db_gate(request).run(_read, label="layers:tile")
        except TileReadTimeout as exc:
            raise TileUnavailableError(str(exc)) from exc

    if cache_key is None:
        tile, db_ms = await _read_gated()
        return _tile_response(tile, versioned=False, timing=f"db;dur={db_ms:.1f}")

    locks = request.app.state.map_tile_locks
    stripe = locks[int(cache_key[:8], 16) % len(locks)]
    async with stripe:
        # Another request for this tile may have populated the cache while this
        # request waited. Recheck before entering the DuckDB execution gate.
        cached = await anyio.to_thread.run_sync(cache.get, cache_key, limiter=limiter)
        if isinstance(cached, bytes):
            return _tile_response(
                cached or None, versioned=True, timing=_CACHE_HIT_TIMING
            )
        # A timeout raises before the set below, so it is never cached. The set
        # completes before the stripe is released, so a request waiting on it
        # finds the tile rather than reading it again.
        tile, db_ms = await _read_gated()
        await anyio.to_thread.run_sync(
            cache.set, cache_key, tile if tile is not None else b"", limiter=limiter
        )
        return _tile_response(tile, versioned=True, timing=f"db;dur={db_ms:.1f}")


__all__ = ["router"]
