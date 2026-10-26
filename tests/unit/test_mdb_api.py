"""Tier 1 — the Mobility Database API client (``_mdb_api``): a refresh token buys
an access token that is reused, and a feed's datasets are read into plain copies."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from ghsci.loaders import _download
from ghsci.loaders.builtins import _mdb_api

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_download, "_resolve", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(_mdb_api, "_access", {})
    monkeypatch.setattr(_mdb_api, "_MIN_GAP_S", 0.0)


def _api(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/tokens":
            assert json.loads(request.content) == {"refresh_token": "refresh-1"}
            return httpx.Response(200, json={"access_token": "access-1"})
        assert request.headers["authorization"] == "Bearer access-1"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "mdb-1901-202409010102",
                    "feed_id": "mdb-1901",
                    "hosted_url": "https://files.mobilitydatabase.org/mdb-1901/x.zip",
                    "downloaded_at": "2024-09-01T01:02:00Z",
                    "hash": "b" * 64,
                    "service_date_range_start": "2024-09-01T00:00:00Z",
                    "service_date_range_end": "2025-06-30",
                    "zipped_folder_size_mb": 2.5,
                },
                {"id": "mdb-1901-202301010000", "feed_id": "mdb-1901"},
            ],
        )

    return httpx.MockTransport(handler)


def test_the_datasets_of_a_feed_are_read_with_an_access_token() -> None:
    seen: list[httpx.Request] = []
    found = _mdb_api.datasets("mdb-1901", "refresh-1", transport=_api(seen))
    assert [r.method + " " + r.url.path for r in seen] == [
        "POST /v1/tokens",
        "GET /v1/gtfs_feeds/mdb-1901/datasets",
    ]
    assert seen[1].url.params["latest"] == "false"
    assert found[0].model_dump() == {
        "id": "mdb-1901-202409010102",
        "downloaded_at": "2024-09-01T01:02:00Z",
        "sha256": "b" * 64,
        "service_start": "20240901",
        "service_end": "20250630",
        "size_bytes": 2_621_440,
    }
    assert found[1].service_start is None and found[1].size_bytes is None


def test_the_access_token_is_reused_until_it_is_old() -> None:
    seen: list[httpx.Request] = []
    for _ in range(3):
        _mdb_api.datasets("mdb-1901", "refresh-1", transport=_api(seen))
    assert [r.url.path for r in seen].count("/v1/tokens") == 1


def test_a_refused_token_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "bad token"})

    with pytest.raises(RuntimeError, match="401"):
        _mdb_api.datasets("mdb-1901", "nope", transport=httpx.MockTransport(handler))


def test_an_access_token_the_api_refuses_is_bought_again_once() -> None:
    """A revoked or expired access token is dropped at its first 401, not reused
    for the rest of its 50 minutes."""
    seen: list[str] = []
    tokens = iter(["stale", "fresh"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tokens":
            seen.append("token")
            return httpx.Response(200, json={"access_token": next(tokens)})
        seen.append(request.headers["authorization"])
        if request.headers["authorization"] == "Bearer stale":
            return httpx.Response(401, json={"detail": "expired"})
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handler)
    assert _mdb_api.datasets("mdb-1901", "refresh-1", transport=transport) == []
    assert _mdb_api.datasets("mdb-1901", "refresh-1", transport=transport) == []
    assert seen == ["token", "Bearer stale", "token", "Bearer fresh", "Bearer fresh"]


def test_an_answer_larger_than_any_real_one_is_refused() -> None:
    def endless() -> Iterator[bytes]:
        while True:
            yield b" " * 2**16

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tokens":
            return httpx.Response(200, json={"access_token": "a"})
        return httpx.Response(200, content=endless())

    with pytest.raises(RuntimeError, match="too much"):
        _mdb_api.datasets(
            "mdb-1901", "refresh-1", transport=httpx.MockTransport(handler)
        )


def test_every_request_has_a_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    deadlines: list[float] = []
    real = _mdb_api.open_public

    def spy(url: str, **kwargs: Any) -> Any:
        deadlines.append(kwargs["deadline"])
        return real(url, **kwargs)

    monkeypatch.setattr(_mdb_api, "open_public", spy)
    _mdb_api.datasets("mdb-1901", "refresh-1", transport=_api([]))
    assert len(deadlines) == 2
    assert all(0 < d - time.monotonic() <= 20 for d in deadlines)


# --- Plan GTFS-5: the wait outside the lock, the replies validated -----------------


def test_a_request_waits_its_turn_without_holding_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each request still starts a second after the one before, but the wait is
    spent outside the lock: a caller waiting its turn holds nobody else up."""
    import time

    t0 = time.monotonic()
    clock = [t0]
    started: list[float] = []
    held_while_waiting: list[bool] = []

    class _Clock:
        @staticmethod
        def monotonic() -> float:
            return clock[0]

        @staticmethod
        def sleep(seconds: float) -> None:
            held_while_waiting.append(_mdb_api._lock.locked())
            clock[0] += seconds

    monkeypatch.setattr(_mdb_api, "time", _Clock)
    monkeypatch.setattr(_mdb_api, "_MIN_GAP_S", 1.0)
    monkeypatch.setattr(_mdb_api, "_last_request", 0.0)
    real = _mdb_api.open_public

    def spy(url: str, **kwargs: Any) -> Any:
        started.append(clock[0])
        return real(url, **kwargs)

    monkeypatch.setattr(_mdb_api, "open_public", spy)
    # Three requests asked for at the same instant (a token, then two lists).
    _mdb_api.datasets("mdb-1901", "refresh-1", transport=_api([]))
    _mdb_api.datasets("mdb-1901", "refresh-1", transport=_api([]))
    assert started == [t0, t0 + 1.0, t0 + 2.0]
    assert held_while_waiting == [False, False]


@pytest.mark.parametrize(
    "token_reply",
    [[], {"token": "x"}, {"access_token": 5}, {"access_token": ""}, "access"],
)
def test_a_token_reply_that_is_not_one_is_refused(token_reply: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=token_reply)

    with pytest.raises(ValueError, match="Mobility Database"):
        _mdb_api.datasets(
            "mdb-1901", "refresh-1", transport=httpx.MockTransport(handler)
        )


@pytest.mark.parametrize(
    "rows",
    [
        {"detail": "not a list"},
        ["mdb-1901-202409010102"],
        [{"feed_id": "mdb-1901"}],
        [{"id": "mdb-1901-1", "zipped_folder_size_mb": "large"}],
        [{"id": "mdb-1901-1", "hash": 7}],
        [{"id": None}],
    ],
)
def test_a_datasets_reply_that_is_not_one_is_refused(rows: Any) -> None:
    """Every reply is read through a model: a shape the API never sends is an
    error the route answers as the catalogue being unavailable, never a 500."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tokens":
            return httpx.Response(200, json={"access_token": "a"})
        return httpx.Response(200, json=rows)

    with pytest.raises(ValueError, match="Mobility Database"):
        _mdb_api.datasets(
            "mdb-1901", "refresh-1", transport=httpx.MockTransport(handler)
        )


def test_fields_the_client_does_not_read_are_ignored() -> None:
    """The API may add fields; only the ones read are checked."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tokens":
            return httpx.Response(200, json={"access_token": "a", "expires_in": 3600})
        return httpx.Response(
            200, json=[{"id": "mdb-1901-1", "validation_report": {"x": 1}}]
        )

    [found] = _mdb_api.datasets(
        "mdb-1901", "refresh-1", transport=httpx.MockTransport(handler)
    )
    assert found.id == "mdb-1901-1" and found.sha256 is None
