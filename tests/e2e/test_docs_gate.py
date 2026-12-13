"""Tier 5 — ``server.enable_docs`` gates the interactive API console.

Swagger UI's "Try it out" issues real mutating requests from the visitor's
browser, and v1 ships no authentication, so on a reachable host the docs are a
console rather than a reference page. They stay on by default (a workstation is
where they earn their keep) and production turns them off.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend
from tests._support.spa import NAVIGATION_HEADERS
from tests._support.workflow_plane import make_control_plane

_DOCS_PATHS = ("/docs", "/redoc", "/docs/oauth2-redirect")
_STRICT_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"


def _frontend(tmp_path: Path) -> Path:
    frontend = tmp_path / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "index.html").write_text("<!doctype html><title>ghsci</title>shell")
    return frontend


@pytest.fixture
def docs_client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path / "db") as backend:
        yield TestClient(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                frontend_dir=_frontend(tmp_path),
                enable_docs=True,
            )
        )


@pytest.fixture
def no_docs_client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path / "db") as backend:
        yield TestClient(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                frontend_dir=_frontend(tmp_path),
                enable_docs=False,
            )
        )


@pytest.fixture
def no_docs_headless(tmp_path: Path) -> Iterator[TestClient]:
    """Docs off and no SPA — the API-only production shape."""
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(
                backend, control_plane=make_control_plane(tmp_path), enable_docs=False
            )
        )


@pytest.mark.e2e
@pytest.mark.parametrize("path", _DOCS_PATHS)
def test_docs_are_served_when_enabled(docs_client: TestClient, path: str) -> None:
    assert docs_client.get(path).status_code == 200


@pytest.mark.e2e
def test_docs_default_to_enabled(tmp_path: Path) -> None:
    """Turning the gate on must stay a no-op for existing callers."""
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        assert client.get("/docs").status_code == 200


@pytest.mark.e2e
@pytest.mark.parametrize("path", _DOCS_PATHS)
def test_docs_routes_are_gone_when_disabled(
    no_docs_headless: TestClient, path: str
) -> None:
    """FastAPI drops /docs/oauth2-redirect together with docs_url, so all three
    disappear from one switch."""
    assert no_docs_headless.get(path).status_code == 404


@pytest.mark.e2e
def test_openapi_schema_survives_the_gate(no_docs_headless: TestClient) -> None:
    """The schema is data, not a console — and FastAPI only registers the docs
    alongside a schema URL, so removing it would break them when re-enabled."""
    response = no_docs_headless.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "GHSCI API"
    assert response.headers["content-security-policy"] == _STRICT_CSP


@pytest.mark.e2e
@pytest.mark.parametrize("path", _DOCS_PATHS)
def test_disabled_docs_paths_get_the_spa_policy_not_the_docs_policy(
    no_docs_client: TestClient, path: str
) -> None:
    """The interaction worth pinning.

    With the SPA mounted at "/", a disabled /docs falls through to the shell.
    Handing that shell the relaxed docs policy would break it: the policy names
    no script hash, and browsers intersect header and meta policies, so the
    shell's own inline bootstrap script would be blocked. The path stops being
    a docs path when the route stops existing.
    """
    response = no_docs_client.get(path, headers=NAVIGATION_HEADERS)
    assert response.status_code == 200
    assert response.text == "<!doctype html><title>ghsci</title>shell"
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert "cdn.jsdelivr.net" not in response.headers["content-security-policy"]


@pytest.mark.e2e
@pytest.mark.parametrize("path", _DOCS_PATHS)
def test_enabled_docs_paths_keep_the_docs_policy(
    docs_client: TestClient, path: str
) -> None:
    csp = docs_client.get(path).headers["content-security-policy"]
    assert csp != _STRICT_CSP
    assert "script-src" in csp


@pytest.mark.e2e
def test_the_gate_does_not_touch_the_api(no_docs_headless: TestClient) -> None:
    assert no_docs_headless.get("/api/v1/health").status_code == 200
