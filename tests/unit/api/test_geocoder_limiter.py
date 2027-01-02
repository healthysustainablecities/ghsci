"""Place and address lookups share one bounded gate.

A lookup can hold a worker thread for a long time (the provider is slow, or its
one-request-a-second lock is taken). Without a gate of their own, enough of them
take every thread of the default pool and the rest of the API stops answering.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api import create_app, dependencies
from ghsci.geocoding import GeocodeSearchResult, GeocodingUnavailable
from ghsci.testing import FakeGeocodingService
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

_SEARCH = "/api/v1/regions/place/search"
_RESOLVE = "/api/v1/regions/place/resolve"
_PREVIEW = "/api/v1/regions/preview"
_BOUNDS = {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]}


@pytest.fixture
def app(tmp_path: Path) -> Iterator[FastAPI]:
    with duckdb_backend(tmp_path) as backend:
        yield create_app(backend, control_plane=make_control_plane(tmp_path))


class _Stuck:
    """A geocoder whose search does not return until it is told to."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.leave = threading.Event()

    def search(self, *_args: Any, **_kwargs: Any) -> GeocodeSearchResult:
        self.entered.set()
        self.leave.wait(10)
        return GeocodeSearchResult()


class _Counting:
    """Stands in for the limiter: counts, never waits."""

    def __init__(self) -> None:
        self.acquired = 0
        self.released = 0

    async def acquire(self) -> None:
        self.acquired += 1

    def release(self) -> None:
        self.released += 1


def test_a_stuck_geocoder_does_not_stop_other_routes(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dependencies, "GEOCODER_WAIT_S", 0.05)
    stuck = _Stuck()
    app.state.geocoder = stuck
    app.state.geocoder_limiter = anyio.CapacityLimiter(1)

    async def scenario() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = asyncio.create_task(client.post(_SEARCH, json={"query": "Turin"}))
            assert await asyncio.to_thread(stuck.entered.wait, 5)
            try:
                second = await client.post(_SEARCH, json={"query": "Milan"})
                other = await client.get("/api/v1/health")
            finally:
                stuck.leave.set()
            return await first, second, other

    first, second, other = asyncio.run(scenario())

    assert second.status_code == 503, second.text
    assert second.json()["code"] == "geocoder_unavailable"
    assert "Retry-After" in second.headers
    assert other.status_code == 200
    assert first.status_code == 200, first.text


def test_a_bounds_preview_that_derives_the_country_goes_through_the_limiter(
    app: FastAPI,
) -> None:
    app.state.geocoder = FakeGeocodingService()
    app.state.geocoder_limiter = counting = _Counting()

    response = TestClient(app).post(
        _PREVIEW, json={"region": _BOUNDS, "derive_country_code": True}
    )

    assert response.status_code == 200, response.text
    assert (counting.acquired, counting.released) == (1, 1)


def test_a_preview_handed_no_geocoder_does_not_wait_for_the_limiter(
    app: FastAPI,
) -> None:
    app.state.geocoder_limiter = counting = _Counting()

    response = TestClient(app).post(_PREVIEW, json={"region": _BOUNDS})

    assert response.status_code == 200, response.text
    assert counting.acquired == 0


def test_the_token_is_released_after_an_error(app: FastAPI) -> None:
    app.state.geocoder = FakeGeocodingService(error=GeocodingUnavailable("down"))
    app.state.geocoder_limiter = counting = _Counting()

    response = TestClient(app).post(_RESOLVE, json={"query": "Turin"})

    assert response.status_code >= 400, response.text
    assert (counting.acquired, counting.released) == (1, 1)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (_SEARCH, {"query": "x" * 1001}),
        (_RESOLVE, {"query": "x" * 1001}),
        (_PREVIEW, {"region": {"kind": "place", "query": "x" * 1001}}),
    ],
)
def test_place_query_longer_than_1000_is_refused(
    app: FastAPI, path: str, body: dict[str, Any]
) -> None:
    app.state.geocoder = FakeGeocodingService()
    app.state.geocoder_limiter = counting = _Counting()

    response = TestClient(app).post(path, json=body)

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "request_validation_failed"
    assert counting.acquired == 0


def test_only_the_helper_reaches_the_geocoder() -> None:
    """A route that took the geocoder itself would run outside the gate."""
    routes = Path(dependencies.__file__).parent / "routes"
    offenders = [
        str(path.relative_to(routes))
        for path in sorted(routes.rglob("*.py"))
        if "get_geocoder" in path.read_text()
    ]
    assert offenders == []
