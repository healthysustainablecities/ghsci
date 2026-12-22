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
import logging
import time
from collections.abc import Mapping
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from fastapi import Path as PathParameter
from starlette.responses import FileResponse

from ghsci.api.analysis_state import AnalysisStateService, AnalysisStatus
from ghsci.api.attribution import published_credits
from ghsci.api.bbox import BBoxDep
from ghsci.api.dependencies import get_control_plane, get_db_gate
from ghsci.api.downloads import file_response, geojson_file, immutable_file
from ghsci.api.errors import (
    PipelineRunningError,
    SupersededGenerationError,
    TileUnavailableError,
)
from ghsci.api.etag import (
    PRIVATE_IMMUTABLE,
    PRIVATE_REVALIDATE,
    etagged_json,
)
from ghsci.api.layers_service import (
    DEFAULT_FEATURE_CAP,
    LastRun,
    LayersManifestResponse,
    MaterializedLayersManifest,
    build_layers_manifest,
    choropleth_values,
    composite_unlisted,
    feature_collection,
    grid_export_values,
    manifest_cache_miss,
    served_manifest,
)
from ghsci.api.map_generation import (
    MapGeneration,
    generation_was_built,
    resolve_current_map_generation,
    unsettled_preparation,
)
from ghsci.api.map_tile_cache import cached, cached_or_produced
from ghsci.api.openapi import content, problem_responses
from ghsci.api.project_db import (
    ensure_project_readable,
    executing_phase,
    open_project_backend_or_404,
    project_db_locked,
)
from ghsci.api.vocabulary import LocaleDep, localized_layer_names
from ghsci.launch.run_launcher import resolve_paths
from ghsci.orchestration.rasters import composite_geotiff, published_composites
from ghsci.spatial.layer_registry import (
    GRID,
    LAYER_REGISTRY,
    MAX_TILE_ZOOM,
    LayerStyle,
)
from ghsci.spatial.pmtiles import REVISION_RE, archive_name, published_archives
from ghsci.storage.errors import (
    NotFoundError,
    PreconditionFailedError,
    TileReadTimeout,
)
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import GlobalBackend

router = APIRouter(prefix="/api/v1/projects", tags=["layers"])

_log = logging.getLogger(__name__)


def _last_run_payload(row: Any) -> LastRun:
    return LastRun(run_id=str(row.id), status=row.status, error=row.error)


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


def _layer_or_404(type_slug: str, project_id: UUID) -> LayerStyle:
    """The layer that stands for the feature type ``type_slug`` where only one can:
    Population for the grid, else the type's first. 404 for a type no layer draws."""
    if type_slug == GRID:
        return LAYER_REGISTRY["population"]
    style = next(
        (s for s in LAYER_REGISTRY.values() if s.feature_type == type_slug), None
    )
    if style is None:
        raise NotFoundError(
            f"unknown layer {type_slug!r}",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    return style


def _requested_generation(
    version: str | None, project_id: UUID, *, what: str
) -> MapGeneration | None:
    """The build a ``v=`` names, ``None`` without one. A malformed one is 404
    before anything touches a database."""
    if version is None:
        return None
    requested = MapGeneration.parse(version)
    if requested is None:
        raise NotFoundError(
            f"unknown {what} generation",
            context={"project_id": str(project_id), "requested_generation": version},
        )
    return requested


def _analysis_data_state(
    backend: GlobalBackend, plane: Any, registry: Any, project_id: ProjectId
) -> tuple[AnalysisStatus, MapGeneration | None, LastRun | None]:
    """The manifest ``data_state`` IS the ``map_layers`` component of Analysis
    State — one freshness vocabulary across the app, no synonym translation."""
    built_generation = resolve_current_map_generation(plane, project_id)
    analysis_state = AnalysisStateService(backend, plane, registry).get_state(
        project_id
    )
    # ``last_run`` is the latest workflow's data-preparation phase — status and
    # error for the manifest's provenance line.
    latest = None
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
            payload, request, cache_control=PRIVATE_REVALIDATE, language=locale
        )

    def served(
        materialized: Mapping[str, Any] | MaterializedLayersManifest,
    ) -> dict[str, Any]:
        """The materialized manifest with its rasters read off the disk."""
        return served_manifest(
            MaterializedLayersManifest.model_validate(materialized),
            artifact_root=resolve_paths(request, ProjectId(project_id)).artifact_root,
        ).model_dump(mode="json")

    def _build() -> Response:
        backend = request.app.state.backend
        plane = get_control_plane(request)
        registry = getattr(request.app.state, "phase_registry", None)
        pid = ProjectId(project_id)
        # One that ended and is not settled counts: the live reads refuse until it is.
        executing = executing_phase(request, project_id) or unsettled_preparation(
            plane, pid, resolve_current_map_generation(plane, pid)
        )

        # A data-preparation phase in flight = the map is being rebuilt: don't
        # open the locked project DB; report "building" + the phase for live
        # progress. An indicator/report phase also holds the DB but does NOT
        # rebuild the map — it's handled below as compute_running, NOT building.
        if executing is not None and executing.phase_key == "data_preparation":
            built = resolve_current_map_generation(plane, pid)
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
                miss = manifest_cache_miss(
                    cached, built, _published_tile_archives(request, pid, built)
                )
                if cached is not None and miss is None:
                    return respond(
                        {
                            **served(cached),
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
        # data version, so a manifest-shape change (a field added)
        # invalidates stale cached rows even when the config — and thus config_hash — is
        # unchanged. Analysis State owns the data-state verdict.
        version = generation.version if generation is not None else None
        last_run_json = (
            last_run.model_dump(mode="json") if last_run is not None else None
        )

        composites = published_composites(resolve_paths(request, pid).artifact_root)
        # Fast path — serve the MATERIALIZED manifest from the global DB without
        # opening the (possibly locked) per-project DB. Only for the baseline
        # scenario (the cache is keyed by build version, not scenario) and only when
        # the cached build matches the current one. The run-state fields are recomputed
        # fresh and overwrite whatever was stored at build time.
        # Guard on ``generation`` rather than ``version``: the two are the same
        # condition (``version`` is None exactly when ``generation`` is, and
        # ``MapGeneration.version`` is a non-optional str), but only this form
        # narrows ``generation`` for ``manifest_cache_miss`` below, which takes a
        # non-optional one.
        if scenario_id is None and generation is not None:
            cached = backend.project_layers_manifest.get(pid)
            miss = manifest_cache_miss(
                cached, generation, _published_tile_archives(request, pid, generation)
            )
            if (
                cached is not None
                and miss is None
                and composite_unlisted(cached, composites)
                and not project_db_locked(request, project_id)
            ):
                miss = "composite_unlisted"
            if cached is not None and miss is None:
                payload = {
                    **served(cached),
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
            _log.info(
                "layers manifest cache MISS (%s) for project %s version %s — rebuilding",
                miss,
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
            composites=composites,
        )
        if scenario_id is None and version is not None:
            # Cache the run-state-NEUTRAL manifest (compute_running stays its default
            # False); the live run-state flag is overlaid per-response below.
            backend.project_layers_manifest.put(
                project_id=pid,
                version=version,
                manifest_json=manifest.model_dump(mode="json"),
            )
        payload = served(manifest)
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
    style = _layer_or_404(type_slug, project_id)
    ensure_project_readable(request, project_id)
    requested = _requested_generation(version, project_id, what="layer")
    if requested is not None and scenario_id is None:
        await _require_current_generation(request, project_id, requested)
    # The grid carries its people as a per-feature property (the heat inputs are in
    # the export); the other feature types carry no value.
    scenario = ScenarioId(scenario_id) if scenario_id is not None else None

    def _read() -> Any:
        project_backend = open_project_backend_or_404(request, project_id)
        # Fetch cap+1 so the response can flag truncation honestly.
        rows = project_backend.feature.list_current_features_geojson(
            feature_type_slug=type_slug,
            scenario_id=scenario,
            bbox=bbox,
            limit=limit + 1,
        )
        return rows, choropleth_values(project_backend, style, scenario)

    rows, values = await get_db_gate(request).run(_read, label="layers:geojson")
    if requested is not None and scenario_id is None:
        ensure_project_readable(request, project_id)
        await _require_current_generation(request, project_id, requested)
    attribute = style.choropleth_attribute
    payload = feature_collection(
        rows,
        cap=limit,
        values={attribute: values} if attribute and values else {},
    ).model_dump(mode="json")
    return etagged_json(
        payload,
        request,
        cache_control=(
            PRIVATE_IMMUTABLE
            if requested is not None and scenario_id is None
            else PRIVATE_REVALIDATE
        ),
    )


@router.get(
    "/{project_id}/layers/{type_slug}/export",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={
        200: {
            "description": "Successful Response",
            "content": content("application/geo+json")["content"]
            | content("image/tiff", binary=True)["content"],
        },
        **problem_responses(409),
    },
)
async def export_layer(project_id: UUID, type_slug: str, request: Request) -> Response:
    """Download one feature type whole. A satellite image (``ndvi_year``,
    ``landsat_hot_season``, ``s2_hot_season``) is a GeoTIFF of its stored pixels, each
    band named, its credit and period in the tags.

    The others are GeoJSON: every current feature. Each grid
    square has its population (``population_total``) and the inputs of the heat
    vulnerability index the project has stored; a square with no value of one omits
    it. The ``/geojson`` feed above is capped for drawing; this is the file a user
    takes away, so it carries the data's credits (``catalog.attribution``) in a
    top-level ``attribution`` member. A top-level ``missing_layers`` names the values
    the project has stored but that could not be read; one it never stored is not
    named.

    - 404 ``not_found`` for an unknown feature type or project, and for a satellite
      image the project does not have.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    style = _layer_or_404(type_slug, project_id)
    ensure_project_readable(request, project_id)

    def _export() -> Response:
        # ponytail: built in memory like the indicator export; stream it if a
        # metro-scale street network ever makes this response too large.
        project_backend = open_project_backend_or_404(request, project_id)
        if style.raster_band is not None:
            root = resolve_paths(request, ProjectId(project_id)).artifact_root
            image = composite_geotiff(project_backend, root, type_slug)
            if image is None:
                raise NotFoundError(
                    f"the project has no satellite image {type_slug!r} to download",
                    context={"type_slug": type_slug, "project_id": str(project_id)},
                )
            return file_response(
                image, media_type="image/tiff", filename=f"{type_slug}.tif"
            )
        rows = project_backend.feature.list_current_features_geojson(
            feature_type_slug=type_slug
        )
        values, missing = (
            grid_export_values(project_backend) if type_slug == GRID else ({}, [])
        )
        collection = feature_collection(rows, cap=len(rows), values=values).model_dump(
            mode="json"
        )
        if missing:
            collection["missing_layers"] = missing
        # A foreign member (RFC 7946 §6.1): readers that do not know it skip it.
        collection["attribution"] = [
            c.model_dump(mode="json")
            for c in published_credits(request, project_id, project_backend)
        ]
        return geojson_file(collection, f"{type_slug}.geojson")

    return await get_db_gate(request).run(_export, label="layers:export")


_MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"
_TILE_CACHE_CONTROL = "private, max-age=60"


def _tile_cache_key(
    *,
    project_id: UUID,
    generation: MapGeneration,
    type_slug: str,
    z: int,
    x: int,
    y: int,
) -> str:
    """Fixed-size cache key for one immutable baseline build tile.

    Takes a parsed ``MapGeneration``, never a raw query string: a key may only
    be minted from a version that has been validated, or an arbitrary ``?v=``
    would mint an arbitrary key and churn the cache at will.
    """
    identity = f"mvt-v3:{project_id}:{generation.version}:{type_slug}:{z}:{x}:{y}"
    return hashlib.sha256(identity.encode()).hexdigest()


_CACHE_HIT_TIMING = 'cache;desc="hit"'


def _tile_response(
    tile: bytes | None, *, versioned: bool, timing: str | None = None
) -> Response:
    """The tile, with ``Server-Timing`` naming where its time went when it went
    anywhere: a cache hit, or the read's own execution time."""
    cache_control = PRIVATE_IMMUTABLE if versioned else _TILE_CACHE_CONTROL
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
    _layer_or_404(type_slug, project_id)
    requested = _requested_generation(version, project_id, what="tile")
    assert requested is not None  # ``v`` is required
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
    return immutable_file(request, archive, "application/vnd.pmtiles")


async def _require_current_generation(
    request: Request, project_id: UUID, requested: MapGeneration
) -> None:
    """Refuse to generate dynamic tile bytes under a version that isn't live.

    A dynamic tile is rendered from the CURRENT canonical tables, so honouring a
    stale ``?v=`` would publish one generation's data under another generation's
    one-year immutable URL — and mint a cache entry under a version the server
    never issued. ``410`` when the project really did build that generation (the
    client re-reads the layers manifest and retries against the live one),
    ``404`` when the version names no build of this project. ``409`` when the
    version is still the published one but the tables may not hold its rows: a later
    data preparation is not settled, or stopped part-way, or the project was reset.

    A caller asks again once it has read: a run may have started, ended or stopped
    while it did.
    """
    plane = get_control_plane(request)
    pid = ProjectId(project_id)

    def _check() -> None:
        current = resolve_current_map_generation(plane, pid)
        if current == requested:
            state = plane.phase_output.get_current(str(pid), "", "data_preparation")
            if state is not None and state.invalidation_reason in (
                "partial_apply",
                "project_reset",  # kept when a run after the reset stops part-way
            ):
                raise PreconditionFailedError(
                    "this layer's data was removed or only partly replaced: run the "
                    "analysis again",
                    context={"project_id": str(project_id)},
                )
            if unsettled_preparation(plane, pid, current) is not None:
                raise PipelineRunningError(str(project_id))
            return
        if generation_was_built(plane, pid, requested):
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
) -> Response:
    style = _layer_or_404(type_slug, project_id)
    if style.transport_hint == "raster":
        # drawn from its value raster (ADR 0027), never as vector tiles
        raise NotFoundError(
            f"layer {type_slug!r} is a raster",
            context={"type_slug": type_slug, "project_id": str(project_id)},
        )
    # A versioned request is a claim about WHICH build's bytes are wanted, answered
    # with a year of immutability. Parse it before anything else — a malformed
    # version is 404 without touching a database.
    requested = _requested_generation(version, project_id, what="tile")
    # Scenario overlays are mutable independently of the baseline build version,
    # so they intentionally bypass this cache. Baseline URLs emitted by the
    # manifest carry `v=<build-version>` and are immutable/cacheable.
    cache_key: str | None = None
    if requested is not None and scenario_id is None:
        cache_key = _tile_cache_key(
            project_id=project_id,
            generation=requested,
            type_slug=type_slug,
            z=z,
            x=x,
            y=y,
        )
        # A HIT is bytes generated earlier under a version that passed validation
        # then — its own version — so serving it needs no revalidation. Only the
        # MISS path pays for the currency lookup, keeping it off the hot path.
        hit = await cached(request, cache_key)
        if hit is not None:
            return _tile_response(hit or None, versioned=True, timing=_CACHE_HIT_TIMING)
        await _require_current_generation(request, project_id, requested)

    # Coordinates outside the XYZ pyramid are empty by definition. Reject them
    # before acquiring a DuckDB slot (and avoid extreme ST_TileEnvelope inputs).
    if x >= 2**z or y >= 2**z:
        return _tile_response(None, versioned=cache_key is not None)
    ensure_project_readable(request, project_id)
    # Half a Web-Mercator pixel: enough to remove invisible line vertices while
    # retaining viewport detail. Applied only to the network line artifact;
    # polygon boundaries and points stay exact.
    simplify_tolerance_m = (
        0.5 * 156_543.033_928_040_97 / (2**z) if type_slug == "network" else None
    )

    def _read() -> tuple[bytes | None, float]:
        started = time.perf_counter()
        project_backend = open_project_backend_or_404(request, project_id)
        tile = project_backend.feature.read_layer_tile(
            type_slug=type_slug,
            z=z,
            x=x,
            y=y,
            scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
            simplify_tolerance_m=simplify_tolerance_m,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        return (bytes(tile) if tile is not None else None), elapsed_ms

    async def _read_gated() -> tuple[bytes | None, float]:
        try:
            return await get_db_gate(request).run(_read, label="layers:tile")
        except TileReadTimeout as exc:
            raise TileUnavailableError(str(exc)) from exc

    if cache_key is None or requested is None:
        tile, db_ms = await _read_gated()
        return _tile_response(tile, versioned=False, timing=f"db;dur={db_ms:.1f}")

    db_ms = 0.0

    async def _produce() -> bytes:
        # A timeout or a refusal raises, so neither is ever cached.
        nonlocal db_ms
        tile, db_ms = await _read_gated()
        ensure_project_readable(request, project_id)
        await _require_current_generation(request, project_id, requested)
        return tile or b""

    tile, was_hit = await cached_or_produced(request, cache_key, _produce)
    timing = _CACHE_HIT_TIMING if was_hit else f"db;dur={db_ms:.1f}"
    return _tile_response(tile or None, versioned=True, timing=timing)


__all__ = ["router"]
