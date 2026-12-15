"""Value tiles of a project's lattice rasters, and their TileJSON (ADR 0027).

A key names a file in the project's raster directory: a grid digest, or a composite
layer key and band. The route reads that file and nothing else — no database — so it
answers while a worker holds the project database. Renders run on threads under
``app.state.raster_render_limiter``, so a burst of tiles leaves the rest of the API
responsive.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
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
from ghsci.orchestration.rasters import rasters_dir
from ghsci.spatial.layer_registry import MAX_TILE_ZOOM
from ghsci.spatial.value_raster import RasterFacts, raster_facts, render_tile
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["rasters"])

_GRID_KEY = re.compile(r"[0-9a-f]{64}")
_COMPOSITE_KEY = re.compile(r"[0-9a-f]{16,64}\.b([1-9][0-9]?)")
_HEADERS = {"Cache-Control": PRIVATE_IMMUTABLE}
#: Facts by ``{project}:{key}``. A key's file is never rewritten, so they never go
#: stale and a tile miss reads them once per process, not from the cache each time.
_FACTS: dict[str, RasterFacts] = {}
_FACTS_MAX = 1024


class RasterTileJson(RasterFacts):
    """A TileJSON 3.0.0 document carrying the raster's facts."""

    tilejson: Literal["3.0.0"] = "3.0.0"
    tiles: list[str]
    tileSize: Literal[256] = 256


class _Gone(Exception):
    """The client left before its render started: render nothing, cache nothing."""


def _raster(request: Request, project_id: UUID, key: str) -> tuple[Path, int]:
    """The file and band a key names. A malformed key is 404 before any disk access:
    a key is matched, never taken as a path."""
    if _GRID_KEY.fullmatch(key):
        band = 1
    elif composite := _COMPOSITE_KEY.fullmatch(key):
        band = int(composite[1])
    else:
        raise _missing(project_id)
    root = resolve_paths(request, ProjectId(project_id)).artifact_root
    return rasters_dir(root) / f"{key}.tif", band


def _missing(project_id: UUID) -> NotFoundError:
    return NotFoundError("unknown raster", context={"project_id": str(project_id)})


async def _render(request: Request, work: Callable[[], bytes]) -> bytes:
    """``work`` on a thread under the render limit, unless the client has left —
    checked before the wait for a slot and again once one is free."""
    if await request.is_disconnected():
        raise _Gone
    async with request.app.state.raster_render_limiter:
        if await request.is_disconnected():
            raise _Gone
        return await anyio.to_thread.run_sync(work)


def _read_facts(project_id: UUID, path: Path, band: int) -> bytes:
    """The facts as JSON, ``b""`` for a file with no finite value. A missing file
    raises, so its absence is never cached: it may be published later."""
    if not path.exists():
        raise _missing(project_id)
    with rasterio.Env(GDAL_CACHEMAX=64):
        facts = raster_facts(path, band)
    return facts.model_dump_json().encode() if facts is not None else b""


async def _facts(
    request: Request, project_id: UUID, key: str, path: Path, band: int
) -> RasterFacts:
    memo = f"{project_id}:{key}"
    if (facts := _FACTS.get(memo)) is not None:
        return facts
    payload, _ = await cached_or_produced(
        request,
        f"raster-json:{memo}",
        lambda: _render(request, lambda: _read_facts(project_id, path, band)),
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
    path, band = _raster(request, project_id, key)
    try:
        facts = await _facts(request, project_id, key, path, band)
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
    path, band = _raster(request, project_id, key)
    tile_key = f"raster:{project_id}:{key}:{z}:{x}:{y}"
    tile = await cached(request, tile_key)
    if tile is None:
        # A file pruned after its facts were cached is still 404, never a render;
        # so is an unknown key, even for a tile outside the pyramid.
        if not await anyio.Path(path).exists():
            raise _missing(project_id)
        if x >= 2**z or y >= 2**z:
            return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_HEADERS)
        try:
            facts = await _facts(request, project_id, key, path, band)

            def _draw() -> bytes:
                with rasterio.Env(GDAL_CACHEMAX=64):
                    return render_tile(path, band, facts, z, x, y) or b""

            tile, _ = await cached_or_produced(
                request, tile_key, lambda: _render(request, _draw)
            )
        except _Gone:
            return _gone()
    if not tile:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_HEADERS)
    return Response(content=tile, media_type="image/png", headers=_HEADERS)


__all__ = ["router"]
