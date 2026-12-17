"""Tier 2 — every error the app answers is a problem document.

17_API_DESIGN.md promises one error shape, ``application/problem+json``. Three
paths answered outside it, each as FastAPI's ``{"detail": ...}`` JSON:

- the DB gate refusing a request under load (503 ``db_unavailable``), raised as
  an ``HTTPException`` — the most common error a busy deployment sends;
- an ``HTTPException`` raised by a route, such as ``/values?minimum=`` outside
  ``format=summary`` (422);
- Starlette's own refusals: 405 for a method a path does not serve, 404 for a
  path off the API surface.

Each keeps its status and headers and gains the problem shape. The probe routes
stand in for raise sites that need a project database to reach; they are added
to the real documentation app, so the handlers under test are the ones
``create_app`` registers.
"""

from __future__ import annotations

from typing import Any, NoReturn

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ghsci.api.db_gate import DbAdmissionError
from ghsci.api.docs_app import build_documentation_app
from ghsci.storage.interfaces.identity import AuthStoreUnavailableError

pytestmark = pytest.mark.unit

_TYPE_BASE = "https://docs.ghsci.org/errors/"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    app = build_documentation_app(tmp_path_factory.mktemp("problems"))

    @app.get("/probe/db-gate", response_model=None)
    def _full_gate() -> NoReturn:
        raise DbAdmissionError("gate_full")

    @app.get("/probe/http-exception", response_model=None)
    def _route_refusal() -> NoReturn:
        raise HTTPException(status_code=422, detail="minimum must be finite")

    @app.get("/probe/auth-store", response_model=None)
    def _store_down() -> NoReturn:
        raise AuthStoreUnavailableError("identity store is closed")

    return TestClient(app)


def _problem(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["status"] == status
    assert body["code"] == code
    assert body["type"] == f"{_TYPE_BASE}{code}"
    assert body["title"] and body["detail"]
    assert body["request_id"] == response.headers["x-request-id"]
    return body


def test_a_full_db_gate_answers_a_503_problem(client: TestClient) -> None:
    response = client.get("/probe/db-gate")
    body = _problem(response, 503, "db_unavailable")
    assert body["context"] == {"reason": "gate_full"}
    assert response.headers["retry-after"] == "1"


def test_an_identity_store_outage_answers_503_on_any_route(client: TestClient) -> None:
    """Not only on the routes that translate it: an admin route reading the
    store without a translator used to answer the 500 catch-all (§4.2)."""
    response = client.get("/probe/auth-store")
    _problem(response, 503, "auth_unavailable")
    assert response.headers["retry-after"] == "10"


def test_a_route_http_exception_answers_a_problem(client: TestClient) -> None:
    body = _problem(client.get("/probe/http-exception"), 422, "unprocessable_content")
    assert body["detail"] == "minimum must be finite"


def test_a_method_the_path_does_not_serve_answers_a_405_problem(
    client: TestClient,
) -> None:
    response = client.delete("/api/v1/health")
    _problem(response, 405, "method_not_allowed")
    # HEAD is answered wherever GET is, so the path takes both.
    assert response.headers["allow"] == "GET, HEAD"


def test_a_path_off_the_api_answers_a_404_problem(client: TestClient) -> None:
    _problem(client.get("/no-such-page"), 404, "not_found")
