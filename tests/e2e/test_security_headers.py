"""Tier 5 — baseline security headers (per 17_API_DESIGN.md)."""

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


_EXPECTED = {
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
}


@pytest.mark.e2e
def test_baseline_headers_on_json_responses(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/enums")
    assert response.status_code == 200
    for header, value in _EXPECTED.items():
        assert response.headers[header] == value
    assert "permissions-policy" in response.headers
    assert response.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    )


@pytest.mark.e2e
def test_baseline_headers_on_problem_json_errors(client: TestClient) -> None:
    response = client.get(
        "/api/v1/projects/00000000-0000-0000-0000-000000000000/snapshots/"
        "00000000-0000-0000-0000-000000000000"
    )
    assert response.status_code == 404
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["content-security-policy"].startswith("default-src 'none'")


@pytest.mark.e2e
def test_docs_csp_is_relaxed(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "script-src" in csp
    assert "cdn.jsdelivr.net" in csp
