"""Tier 5 — baseline security headers (per 17_API_DESIGN.md)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend
from tests._support.spa import NAVIGATION_HEADERS
from tests._support.workflow_plane import make_control_plane


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )


@pytest.fixture
def spa_client(tmp_path: Path) -> Iterator[TestClient]:
    """A client whose app also serves a (minimal) static frontend at ``/``.

    Enough to exercise the SPA response class: the real build is not needed,
    only a directory with an ``index.html`` for the fallback to return.
    """
    frontend = tmp_path / "frontend"
    (frontend / "_app").mkdir(parents=True)
    (frontend / "index.html").write_text("<!doctype html><title>ghsci</title>")
    (frontend / "_app" / "chunk.js").write_text("export const x = 1;")
    with duckdb_backend(tmp_path / "db") as backend:
        yield TestClient(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                frontend_dir=frontend,
            )
        )


_EXPECTED = {
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
}

_STRICT_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"


@pytest.mark.e2e
def test_baseline_headers_on_json_responses(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/enums")
    assert response.status_code == 200
    for header, value in _EXPECTED.items():
        assert response.headers[header] == value
    assert "permissions-policy" in response.headers
    assert response.headers["content-security-policy"] == _STRICT_CSP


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
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/docs/oauth2-redirect"])
def test_docs_pages_get_the_relaxed_docs_csp(client: TestClient, path: str) -> None:
    """The three docs routes execute inline bundles, so they need their own
    policy. ``/docs/oauth2-redirect`` was previously absent from the table and
    silently received the strict API policy."""
    response = client.get(path)
    csp = response.headers["content-security-policy"]
    assert csp != _STRICT_CSP
    assert "script-src" in csp


@pytest.mark.e2e
def test_openapi_json_keeps_the_strict_api_csp(client: TestClient) -> None:
    """``/openapi.json`` is served data, not a page that runs Swagger's bundle,
    so it belongs with the API and not with the docs pages it feeds."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == _STRICT_CSP


@pytest.mark.e2e
@pytest.mark.parametrize("path", ["/", "/settings/population"])
def test_spa_documents_carry_only_frame_ancestors(
    spa_client: TestClient, path: str
) -> None:
    """The static shell ships its own policy in a <meta> tag with build-time
    hashes. Browsers enforce the intersection of header and meta, so a header
    fetch directive here would block the shell's own inline bootstrap script.
    ``frame-ancestors`` is ignored in meta, so the header owes exactly that."""
    response = spa_client.get(path, headers=NAVIGATION_HEADERS)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    csp = response.headers["content-security-policy"]
    assert csp == "frame-ancestors 'none'"
    for directive in ("script-src", "style-src", "connect-src", "default-src"):
        assert directive not in csp
    # Clickjacking protection survives via the legacy header.
    assert response.headers["x-frame-options"] == "DENY"


@pytest.mark.e2e
@pytest.mark.parametrize("path", ["/", "/settings/population"])
def test_spa_documents_must_revalidate(spa_client: TestClient, path: str) -> None:
    """A cached shell names hashed chunks that a later build no longer has."""
    response = spa_client.get(path, headers=NAVIGATION_HEADERS)
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.e2e
def test_unmatched_api_path_keeps_the_strict_csp(spa_client: TestClient) -> None:
    """The catch-all guard's 404 is an API response and must not be relaxed
    into the SPA class just because no route matched."""
    response = spa_client.get("/api/v1/nonexistent", headers={"Accept": "*/*"})
    assert response.status_code == 404
    assert response.headers["content-security-policy"] == _STRICT_CSP
