"""Tier 5 — CORS preflight + actual-request behavior (per 17_API_DESIGN.md)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


@pytest.mark.e2e
def test_preflight_returns_expected_headers(client: TestClient) -> None:
    response = client.options(
        "/api/v1/catalog/enums",
        headers={
            "Origin": "https://example.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Idempotency-Key, traceparent",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] in {
        "*",
        "https://example.com",
    }
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "idempotency-key" in allowed
    assert "traceparent" in allowed


@pytest.mark.e2e
def test_actual_request_exposes_etag_and_request_id(client: TestClient) -> None:
    response = client.get(
        "/api/v1/catalog/enums", headers={"Origin": "https://example.com"}
    )
    assert response.status_code == 200
    exposed = response.headers["access-control-expose-headers"].lower()
    for header in ("etag", "x-request-id", "idempotent-replayed"):
        assert header in exposed
