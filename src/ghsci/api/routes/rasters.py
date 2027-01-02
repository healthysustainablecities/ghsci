"""Value tiles of a project's lattice rasters, and their TileJSON (ADR 0027).

A key names a record in the project's raster directory, or a composite's file. The route
reads that record and the files it names and nothing else — no database — so it answers
while a worker holds the project database. Renders run on the threads of
``app.state.raster_render_pool`` under ``app.state.raster_render_limiter``, so a burst
of tiles leaves the rest of the API responsive.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

import anyio
import rasterio
from fastapi import APIRouter, Request, Response, status
from fastapi import Path as PathParameter

from ghsci.api.etag import PRIVATE_IMMUTABLE
from ghsci.api.map_tile_cache import cached, cached_or_produced
from ghsci.api.openapi import content, problem_responses
from ghsci.launch.run_launcher import resolve_paths
from ghsci.orchestration.rasters import raster_files
from ghsci.spatial.layer_registry import MAX_TILE_ZOOM
from ghsci.spatial.value_raster import (
    RasterFacts,
    RasterFiles,
    raster_facts,
    render_tile,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["rasters"])

_log = logging.getLogger(__name__)

_HEADERS = {"Cache-Control": PRIVATE_IMMUTABLE}
#: Facts by ``{project}:{key}``; in the tile cache as ``raster-facts:`` since the
#: transform follows the client's coordinates (``raster-json:`` held the lattice's).
#: A key's files never change, so a tile miss reads them
#: once per process, not from the cache each time. They go when a file is damaged.
_FACTS: dict[str, RasterFacts] = {}
_FACTS_MAX = 1024


class RasterTileJson(RasterFacts):
    """A TileJSON 3.0.0 document carrying the raster's facts."""

    tilejson: Literal["3.0.0"] = "3.0.0"
    tiles: list[str]
    tileSize: Literal[256] = 256


class _Gone(Exception):
    """The client left before its render started: render nothing, cache nothing."""


async def _raster(request: Request, project_id: UUID, key: str) -> RasterFiles:
    """The files a key names; 404 when it names none, or one of them is gone."""
    root = resolve_paths(request, ProjectId(project_id)).artifact_root
    files = await anyio.to_thread.run_sync(raster_files, root, key)
    if files is None:
        raise _missing(project_id)
    return files


def _missing(project_id: UUID) -> NotFoundError:
    return NotFoundError("unknown raster", context={"project_id": str(project_id)})


async def _render(
    request: Request, project_id: UUID, work: Callable[[], bytes]
) -> bytes:
    """``work`` on a thread under the render limit, unless the client has left —
    checked before the wait for a slot and again once one is free. A file that cannot
    be read is a layer the map does not have: 404, never cached."""
    if await request.is_disconnected():
        raise _Gone
    async with request.app.state.raster_render_limiter:
        if await request.is_disconnected():
            raise _Gone
        try:
            # Shielded, as anyio's own threads are: a cancelled request keeps its slot
            # until the thread is free.
            with anyio.CancelScope(shield=True):
                drawn = await asyncio.get_running_loop().run_in_executor(
                    request.app.state.raster_render_pool, work
                )
            return drawn
        except OSError as exc:
            _log.warning("a raster of project %s cannot be read: %s", project_id, exc)
            raise _missing(project_id) from exc


async def _forget_facts(request: Request, project_id: UUID, key: str) -> None:
    memo = f"{project_id}:{key}"
    _FACTS.pop(memo, None)
    await anyio.to_thread.run_sync(
        request.app.state.map_tile_cache.delete, f"raster-facts:{memo}"
    )


def _read_facts(files: RasterFiles) -> bytes:
    """The facts as JSON, ``b""`` for files with no finite value."""
    with rasterio.Env(GDAL_CACHEMAX=64):
        facts = raster_facts(files)
    return facts.model_dump_json().encode() if facts is not None else b""


async def _facts(
    request: Request, project_id: UUID, key: str, files: RasterFiles
) -> RasterFacts:
    memo = f"{project_id}:{key}"
    if (facts := _FACTS.get(memo)) is not None:
        return facts
    payload, _ = await cached_or_produced(
        request,
        f"raster-facts:{memo}",
        lambda: _render(request, project_id, lambda: _read_facts(files)),
    )
    if not payload:
        raise _missing(project_id)
    facts = RasterFacts.model_validate_json(payload)
    if len(_FACTS) >= _FACTS_MAX:
        _FACTS.clear()  # ponytail: drop all at the bound; an LRU if keys churn
    _FACTS[memo] = facts
    return facts


def _gone() -> Response:
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"}
    )


@router.get(
    "/{project_id}/rasters/{key}.json",
    response_model=RasterTileJson,
    responses=problem_responses(404),
)
async def get_raster_tilejson(
    project_id: UUID, key: str, request: Request, response: Response
) -> RasterTileJson | Response:
    files = await _raster(request, project_id, key)
    try:
        facts = await _facts(request, project_id, key, files)
    except _Gone:
        return _gone()
    response.headers.update(_HEADERS)
    tiles = f"/api/v1/projects/{project_id}/rasters/{key}/{{z}}/{{x}}/{{y}}.png"
    return RasterTileJson(**facts.model_dump(), tiles=[tiles])


@router.get(
    "/{project_id}/rasters/{key}/{z}/{x}/{y}.png",
    response_class=Response,
    responses={
        200: content("image/png", binary=True),
        204: {"description": "No cell of the raster holds a value in this tile"},
        **problem_responses(404),
    },
)
async def get_raster_tile(
    project_id: UUID,
    key: str,
    z: Annotated[int, PathParameter(ge=0, le=MAX_TILE_ZOOM)],
    x: Annotated[int, PathParameter(ge=0)],
    y: Annotated[int, PathParameter(ge=0)],
    request: Request,
) -> Response:
    tile_key = f"raster:{project_id}:{key}:{z}:{x}:{y}"
    tile = await cached(request, tile_key)
    if tile is None:
        # A file pruned after its facts were cached is still 404, never a render;
        # so is an unknown key, even for a tile outside the pyramid.
        files = await _raster(request, project_id, key)
        if x >= 2**z or y >= 2**z:
            return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_HEADERS)
        try:
            facts = await _facts(request, project_id, key, files)

            def _draw() -> bytes:
                with rasterio.Env(GDAL_CACHEMAX=64):
                    return render_tile(files, facts, z, x, y) or b""

            tile, _ = await cached_or_produced(
                request, tile_key, lambda: _render(request, project_id, _draw)
            )
        except NotFoundError:
            # Read before the file was damaged: the TileJSON must say 404 too.
            await _forget_facts(request, project_id, key)
            raise
        except _Gone:
            return _gone()
    if not tile:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_HEADERS)
    return Response(content=tile, media_type="image/png", headers=_HEADERS)


__all__ = ["router"]
