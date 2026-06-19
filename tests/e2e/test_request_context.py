"""Tier 5 — request-context middleware (X-Request-ID + traceparent)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend

_TRACEPARENT_RE = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


@pytest.mark.e2e
def test_server_generates_request_id_and_traceparent(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/enums")
    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    traceparent = response.headers["traceparent"]
    assert len(request_id) == 36  # uuid4
    assert _TRACEPARENT_RE.fullmatch(traceparent)


@pytest.mark.e2e
def test_client_supplied_request_id_is_echoed(client: TestClient) -> None:
    supplied = "01HXY3M0K7E9V0F2CDS8N0XK3R"
    response = client.get("/api/v1/catalog/enums", headers={"X-Request-ID": supplied})
    assert response.headers["x-request-id"] == supplied


@pytest.mark.e2e
def test_well_formed_traceparent_is_echoed(client: TestClient) -> None:
    supplied = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    response = client.get("/api/v1/catalog/enums", headers={"traceparent": supplied})
    assert response.headers["traceparent"] == supplied


@pytest.mark.e2e
def test_malformed_traceparent_is_replaced(client: TestClient) -> None:
    response = client.get(
        "/api/v1/catalog/enums", headers={"traceparent": "not-a-valid-traceparent"}
    )
    emitted = response.headers["traceparent"]
    assert emitted != "not-a-valid-traceparent"
    assert _TRACEPARENT_RE.fullmatch(emitted)


@pytest.mark.e2e
def test_request_id_present_on_problem_json_responses(client: TestClient) -> None:
    response = client.get(
        "/api/v1/projects/00000000-0000-0000-0000-000000000000/snapshots",
        params={"page_token": "garbage"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["request_id"] == response.headers["x-request-id"]
    assert body["trace_id"]


# ---- F21: body-size limit guard ------------------------------------------


def test_oversized_body_rejected_with_413(tmp_path: Path) -> None:
    """A request whose Content-Length exceeds the configured limit is
    rejected up front with an RFC 9457 413, before any handler reads it."""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, max_body_bytes=1024)
        small_client = TestClient(app)
        # 2 KB body > 1 KB limit.
        resp = small_client.post(
            "/api/v1/config/validate",
            content=b"x" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 413
        assert resp.headers["content-type"].startswith("application/problem+json")
        assert resp.json()["code"] == "payload_too_large"


def test_within_limit_body_not_rejected_by_size_guard(tmp_path: Path) -> None:
    """A body under the limit passes the size guard (the endpoint may still
    400 on content, but NOT 413)."""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, max_body_bytes=1024 * 1024)
        ok_client = TestClient(app)
        resp = ok_client.post(
            "/api/v1/config/validate",
            content=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code != 413


def test_oversized_streamed_body_without_content_length_rejected(
    tmp_path: Path,
) -> None:
    """The guard must measure the ACTUAL stream, not trust Content-Length: a
    chunked request (no Content-Length header) that streams past the limit is
    still rejected with 413. (Codex adversarial review: header-only checking
    was bypassable.)"""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, max_body_bytes=1024)
        small_client = TestClient(app)

        def _stream() -> object:
            # An iterable body makes httpx use chunked transfer-encoding, so no
            # Content-Length header is sent.
            yield b"x" * 2048

        resp = small_client.post(
            "/api/v1/config/validate",
            content=_stream(),
            headers={"Content-Type": "application/json"},
        )
        assert "content-length" not in {k.lower() for k in resp.request.headers}
        assert resp.status_code == 413
        assert resp.json()["code"] == "payload_too_large"


def test_understated_content_length_still_rejected(tmp_path: Path) -> None:
    """A client that LIES with a small Content-Length but streams more bytes is
    caught by the receive-stream byte count, not the header."""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, max_body_bytes=1024)
        small_client = TestClient(app)
        # httpx computes a correct Content-Length for a bytes body; the receive
        # count is what rejects this 2 KB body regardless. (A literally-forged
        # header isn't expressible via TestClient, but this exercises the same
        # count-based path.)
        resp = small_client.post(
            "/api/v1/config/validate",
            content=b"y" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 413
