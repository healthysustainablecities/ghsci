"""Tier 5 — the SPA mount at ``/`` must not leak HTML onto the API surface.

FastAPI serves the built SPA as low-priority routes: real path operations are
checked first, and only an unmatched path falls through to the static build.
That fallback returns ``index.html`` whenever ``Accept`` admits HTML *or a bare*
``*/*`` — the default for ``curl``, ``requests`` and most HTTP clients — so a
mistyped API path would answer HTML 200 instead of a problem document. The
``/api`` catch-all guard in ``create_app`` closes that.

Everything here is black-box: status, content type and body. Nothing asserts
FastAPI's internal route bookkeeping, which is not a public contract.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend
from tests._support.spa import NAVIGATION_HEADERS
from tests._support.workflow_plane import make_control_plane

_SHELL = "<!doctype html><title>ghsci</title><p>shell</p>"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp_path = tmp_path_factory.mktemp("spa")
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


@pytest.fixture(scope="module")
def headless_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """No frontend configured — the API-only deployment shape, and how every
    other test in the suite builds the app."""
    tmp_path = tmp_path_factory.mktemp("headless")
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )


# --- the SPA is served -------------------------------------------------------


@pytest.mark.e2e
def test_root_serves_the_shell(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "shell" in response.text


@pytest.mark.e2e
@pytest.mark.parametrize("path", ["/explore", "/a/b/c"])
def test_deep_links_return_the_same_shell(client: TestClient, path: str) -> None:
    """Client-side routing: any non-file path is the SPA's to resolve.

    A NAVIGATION, because that is the only thing the shell is for. See
    `tests/_support/spa.py`."""
    response = client.get(path, headers=NAVIGATION_HEADERS)
    assert response.status_code == 200
    assert response.text == _SHELL


@pytest.mark.e2e
@pytest.mark.parametrize("path", ["/explore", "/a/b/c"])
@pytest.mark.parametrize("accept", ["*/*", "application/json"])
def test_deep_links_are_404_for_a_non_navigating_client(
    client: TestClient, path: str, accept: str
) -> None:
    """The other half of the contract, and the reason the gate exists.

    An unknown path is not a document unless someone asked for a document. A
    client that did not — `curl`, `requests`, a fetch for JSON — gets an honest
    404 instead of an HTML 200 it cannot parse."""
    response = client.get(path, headers={"Accept": accept})
    assert response.status_code == 404
    assert _SHELL not in response.text


@pytest.mark.e2e
def test_static_assets_are_served(client: TestClient) -> None:
    response = client.get("/_app/chunk.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")


@pytest.mark.e2e
def test_a_missing_asset_is_404_not_the_shell(client: TestClient) -> None:
    """A request for a file that does not exist must fail, not silently return
    HTML — otherwise a stale chunk reference looks like a successful load and
    fails later as a syntax error."""
    response = client.get("/_app/does-not-exist.js")
    assert response.status_code == 404
    assert "shell" not in response.text


@pytest.mark.e2e
def test_app_level_dependencies_stay_empty(client: TestClient) -> None:
    """The shell must load with no session, in every auth phase
    (21_MULTI_USER.md §4.1). An app-wide dependency list is inherited by
    ``app.frontend()``'s route group, so an auth dependency added at
    ``FastAPI(dependencies=...)`` would gate ``GET /`` itself: ``/login`` becomes
    unreachable and the only recovery is a redeploy. Cross-cutting dependencies
    belong on the ``include_router`` calls."""
    assert client.app.router.dependencies == []  # type: ignore[attr-defined]


# --- the API is not shadowed -------------------------------------------------


@pytest.mark.e2e
def test_real_api_route_still_resolves(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")


@pytest.mark.e2e
def test_docs_and_openapi_still_resolve(client: TestClient) -> None:
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200


@pytest.mark.e2e
@pytest.mark.parametrize("path", ["/api", "/api/", "/api/v1/nonexistent"])
@pytest.mark.parametrize("accept", ["*/*", "text/html", "application/json"])
def test_unmatched_api_paths_return_problem_json(
    client: TestClient, path: str, accept: str
) -> None:
    """``*/*`` is the case that matters: it is what curl and requests send by
    default, and it satisfies FastAPI's navigation heuristic, so without the
    guard these would all be HTML 200. The bare ``/api`` has a route of its own:
    ``/api/{rest:path}`` does not match it."""
    response = client.get(path, headers={"Accept": accept})
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 404
    assert body["code"] == "not_found"


@pytest.mark.e2e
def test_head_on_an_unmatched_api_path_is_404(client: TestClient) -> None:
    assert client.head("/api/v1/nonexistent").status_code == 404


@pytest.mark.e2e
def test_unmatched_api_paths_still_404_without_a_frontend(
    headless_client: TestClient,
) -> None:
    """The guard is unconditional, so API behaviour does not depend on whether
    a frontend happens to be mounted."""
    response = headless_client.get("/api/v1/nonexistent", headers={"Accept": "*/*"})
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.e2e
def test_no_api_route_lacks_a_get_handler(client: TestClient) -> None:
    """Pins the guard's only real cost.

    The guard claims GET/HEAD across ``/api/*``, so a GET against a path that
    exists but has no GET handler answers 404 rather than Starlette's 405. No
    such route exists today. If one is ever added, this fails — decide then
    whether that endpoint needs the 405 back, rather than discovering the
    downgrade in production.
    """
    offenders = sorted(
        getattr(route, "path", "")
        for route in client.app.routes  # type: ignore[attr-defined]
        if "POST" in (getattr(route, "methods", None) or set())
        and not {"GET", "HEAD"} & (getattr(route, "methods", None) or set())
    )
    assert offenders == []


@pytest.mark.e2e
def test_other_methods_are_untouched_by_the_guard(client: TestClient) -> None:
    """The guard is GET/HEAD only, so a wrong-method request against a real
    route still gets Starlette's 405 rather than the catch-all's 404."""
    response = client.delete("/api/v1/health")
    assert response.status_code == 405


# --- the mount is optional ---------------------------------------------------


@pytest.mark.e2e
def test_no_frontend_configured_means_no_shell(headless_client: TestClient) -> None:
    """``frontend_dir=None`` must not mount anything: ``check_dir=True`` would
    otherwise raise at construction for every API-only caller."""
    assert headless_client.get("/").status_code == 404
