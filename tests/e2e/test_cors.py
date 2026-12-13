"""Tier 5 — CORS preflight + actual-request behavior (per 17_API_DESIGN.md).

FastAPI serves the SPA itself, so the browser is same-origin and no CORS grant
is needed. ``CorsSettings.allow_origins`` therefore defaults to empty and a
foreign origin is refused; a split-origin deployment must opt in explicitly.

CORS is not a CSRF control — it governs what another origin's JavaScript may
*read* from a response, not whether the request was made.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings.deployment import CorsSettings
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )


@pytest.fixture
def cross_origin_client(tmp_path: Path) -> Iterator[TestClient]:
    """An app explicitly configured for a split-origin deployment."""
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                cors=CorsSettings(allow_origins=["https://example.com"]),
            )
        )


@pytest.mark.e2e
def test_default_config_allows_no_origins() -> None:
    """Guards the shipped default. The previous ``["*"]`` let any web origin
    call the mutating API in every deployment that never set the variable."""
    assert CorsSettings().allow_origins == []


@pytest.mark.e2e
def test_preflight_is_refused_by_default(client: TestClient) -> None:
    response = client.options(
        "/api/v1/catalog/enums",
        headers={
            "Origin": "https://example.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Idempotency-Key, traceparent",
        },
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.e2e
def test_actual_request_from_a_foreign_origin_is_not_granted(
    client: TestClient,
) -> None:
    """The request still succeeds — CORS is enforced in the browser, not the
    server — but no grant is issued, so the caller's JS cannot read it."""
    response = client.get(
        "/api/v1/catalog/enums", headers={"Origin": "https://example.com"}
    )
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.e2e
def test_preflight_returns_expected_headers_when_origin_allowed(
    cross_origin_client: TestClient,
) -> None:
    response = cross_origin_client.options(
        "/api/v1/catalog/enums",
        headers={
            "Origin": "https://example.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Idempotency-Key, traceparent",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://example.com"
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "idempotency-key" in allowed
    assert "traceparent" in allowed


@pytest.mark.e2e
def test_actual_request_exposes_etag_and_request_id(
    cross_origin_client: TestClient,
) -> None:
    response = cross_origin_client.get(
        "/api/v1/catalog/enums", headers={"Origin": "https://example.com"}
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://example.com"
    exposed = response.headers["access-control-expose-headers"].lower()
    for header in ("etag", "x-request-id", "idempotent-replayed"):
        assert header in exposed


@pytest.mark.e2e
def test_preflight_allows_patch(cross_origin_client: TestClient) -> None:
    """Preferences, users and access requests are edited with PATCH; a
    split-origin console was refused all three at the preflight."""
    response = cross_origin_client.options(
        "/api/v1/auth/me/preferences",
        headers={
            "Origin": "https://example.com",
            "Access-Control-Request-Method": "PATCH",
        },
    )
    assert response.status_code == 200
    allowed = [
        m.strip() for m in response.headers["access-control-allow-methods"].split(",")
    ]
    assert "PATCH" in allowed


@pytest.mark.e2e
def test_actual_request_exposes_the_paging_and_rate_limit_fields(
    cross_origin_client: TestClient,
) -> None:
    response = cross_origin_client.get(
        "/api/v1/catalog/enums", headers={"Origin": "https://example.com"}
    )
    exposed = response.headers["access-control-expose-headers"].lower()
    for header in ("link", "ratelimit", "ratelimit-policy", "retry-after"):
        assert header in [h.strip() for h in exposed.split(",")]
