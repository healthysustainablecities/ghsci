"""Tier 2 — the body-size guard gives the app the request body, not a false disconnect.

``BodySizeLimitMiddleware`` buffers the request body, then replays it to the app.
After the replay it answered every further ``receive()`` with ``http.disconnect``.
A response that watches ``receive()`` for one took that as the client gone and
sent nothing: Starlette's ``StreamingResponse``, and its ``FileResponse`` from
1.9 on, do so on an ASGI spec below 2.4, which uvicorn reports. Dependabot's
Starlette 1.9 bump (#798) served the PMTiles archives empty.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from ghsci.api.middleware.body_size import BodySizeLimitMiddleware

pytestmark = pytest.mark.unit

_ARCHIVE = b"PMTiles\x03" + bytes(range(32))


def _client(tmp_path: Path) -> TestClient:
    archive = tmp_path / "network.pmtiles"
    archive.write_bytes(_ARCHIVE)

    async def file(request: Request) -> Response:
        return FileResponse(archive, media_type="application/vnd.pmtiles")

    async def chunks() -> AsyncIterator[bytes]:
        for n in range(5):
            await asyncio.sleep(0.01)
            yield f"row{n};".encode()

    async def stream(request: Request) -> Response:
        return StreamingResponse(chunks(), media_type="text/csv")

    async def echo(request: Request) -> Response:
        return Response(await request.body())

    app = Starlette(
        routes=[
            Route("/file", file),
            Route("/stream", stream),
            Route("/echo", echo, methods=["POST"]),
        ]
    )
    return TestClient(BodySizeLimitMiddleware(app, max_body_bytes=64))


def test_a_file_range_is_sent_whole(tmp_path: Path) -> None:
    response = _client(tmp_path).get("/file", headers={"Range": "bytes=0-7"})
    assert response.status_code == 206
    assert response.content == b"PMTiles\x03"


def test_a_whole_file_is_sent_whole(tmp_path: Path) -> None:
    response = _client(tmp_path).get("/file")
    assert response.content == _ARCHIVE


def test_a_streamed_response_is_sent_whole(tmp_path: Path) -> None:
    response = _client(tmp_path).get("/stream")
    assert response.content == b"row0;row1;row2;row3;row4;"


def test_the_request_body_still_reaches_the_app_and_the_limit_holds(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    assert client.post("/echo", content=b"x" * 64).content == b"x" * 64
    assert client.post("/echo", content=b"x" * 65).status_code == 413
