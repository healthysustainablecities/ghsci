"""Tier 5 — the SPA shell is reachable with no session, in every auth phase.

The direct regression net for the 21_MULTI_USER.md §4.1 blocker: an app-wide
dependency list is inherited by ``app.frontend()``'s route group, so a future
auth dependency added at ``FastAPI(dependencies=...)`` would gate ``GET /``
itself — ``/login`` becomes unreachable and the only recovery is a redeploy.
This test fails the moment anyone puts a dependency back at app level, which
is why it exists from phase 0, before any auth code does.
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

pytestmark = pytest.mark.e2e

_SHELL = "<!doctype html><title>ghsci</title><p>shell</p>"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    frontend = tmp_path / "frontend"
    (frontend / "_app").mkdir(parents=True)
    (frontend / "index.html").write_text(_SHELL)
    (frontend / "_app" / "chunk.js").write_text("export const x = 1;")
    with duckdb_backend(tmp_path / "db") as backend:
        yield TestClient(
            create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                frontend_dir=frontend,
            )
        )


def test_shell_serves_without_a_session(client: TestClient) -> None:
    response = client.get("/", headers=NAVIGATION_HEADERS)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "shell" in response.text


def test_hashed_asset_serves_without_a_session(client: TestClient) -> None:
    response = client.get("/_app/chunk.js")
    assert response.status_code == 200


def test_app_level_dependencies_stay_empty(client: TestClient) -> None:
    """The §4.1 invariant, asserted directly: nothing may reattach a dependency
    at ``FastAPI(dependencies=...)`` — cross-cutting dependencies belong on the
    ``include_router`` calls."""
    assert client.app.router.dependencies == []  # type: ignore[union-attr]
