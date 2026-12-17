"""Tier 5 — ``server.enable_docs`` gates the interactive API console.

Swagger UI's "Try it out" issues real mutating requests from the visitor's
browser, and v1 ships no authentication, so on a reachable host the docs are a
console rather than a reference page. They stay on by default (a workstation is
where they earn their keep) and production turns them off.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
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


@contextmanager
def _client(
    tmp_path: Path, *, spa: bool = True, **options: bool
) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path / "db") as backend:
        yield TestClient(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                frontend_dir=_frontend(tmp_path) if spa else None,
                **options,
            )
        )


@pytest.mark.e2e
def test_docs_are_served_by_default_under_their_own_policy(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        for path in _DOCS_PATHS:
            response = client.get(path)
            assert response.status_code == 200, path
            csp = response.headers["content-security-policy"]
            assert csp != _STRICT_CSP and "script-src" in csp, path


@pytest.mark.e2e
def test_disabled_docs_are_gone_and_the_api_stays(tmp_path: Path) -> None:
    """One switch drops all three docs routes. The schema is data, not a console,
    and FastAPI only registers the docs alongside a schema URL, so it stays."""
    with _client(tmp_path, spa=False, enable_docs=False) as client:
        for path in _DOCS_PATHS:
            assert client.get(path).status_code == 404, path
        response = client.get("/openapi.json")
        assert response.status_code == 200
        assert response.json()["info"]["title"] == "GHSCI API"
        assert response.headers["content-security-policy"] == _STRICT_CSP
        assert client.get("/api/v1/health").status_code == 200


@pytest.mark.e2e
def test_disabled_docs_paths_get_the_spa_policy_not_the_docs_policy(
    tmp_path: Path,
) -> None:
    """With the SPA mounted at "/", a disabled /docs falls through to the shell.
    The docs policy names no script hash, and browsers intersect header and meta
    policies, so it would block the shell's own inline bootstrap script."""
    with _client(tmp_path, enable_docs=False) as client:
        for path in _DOCS_PATHS:
            response = client.get(path, headers=NAVIGATION_HEADERS)
            assert response.status_code == 200, path
            assert response.text == "<!doctype html><title>ghsci</title>shell"
            assert response.headers["content-security-policy"] == (
                "frame-ancestors 'none'"
            )
