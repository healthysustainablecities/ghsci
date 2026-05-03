"""Tier 5 — request-context middleware (X-Request-ID + traceparent)."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend

_TRACEPARENT_RE = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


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
