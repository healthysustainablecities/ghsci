"""Tier 5 — the public template catalog and authenticated instantiation.

The catalog is the only non-health public surface, so what it does NOT expose
matters as much as what it does: no project data, no computation, and no way to
create anything without a session.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.auth.passwords import PasswordService
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.templates import PROJECT_TEMPLATES
from tests._support.auth_http import DEFAULT_PASSWORD
from tests._support.duckdb_backend import duckdb_backend
from tests._support.identity import seed_user
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane

_TEMPLATE = PROJECT_TEMPLATES[0]


@pytest.fixture
def client(tmp_path: Path):
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        attach_workflow_plane(app)
        yield TestClient(app)


@pytest.mark.e2e
def test_the_catalog_is_readable_without_a_session(client: TestClient) -> None:
    response = client.get("/api/v1/templates")

    assert response.status_code == 200
    body = response.json()
    assert [entry["id"] for entry in body] == [t.id for t in PROJECT_TEMPLATES]
    entry = body[0]
    assert entry["version"] == _TEMPLATE.version
    assert entry["config_hash"] == _TEMPLATE.config_hash
    assert entry["estimated_runtime_minutes"] > 0


@pytest.mark.e2e
def test_the_public_dto_never_leaks_the_project_config(client: TestClient) -> None:
    """A template's config names bundled locators and dataset provenance. The
    catalog page needs none of it, and this is an anonymous endpoint."""

    detail = client.get(f"/api/v1/templates/{_TEMPLATE.id}").json()

    assert "config" not in detail
    assert "sources" not in detail
    serialized = repr(detail)
    assert "package://" not in serialized
    assert _TEMPLATE.config.region.path not in serialized


@pytest.mark.e2e
def test_detail_is_conditionally_cacheable(client: TestClient) -> None:
    response = client.get(f"/api/v1/templates/{_TEMPLATE.id}")

    assert response.status_code == 200
    assert response.headers["ETag"].startswith('W/"las-palmas-')
    assert response.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.e2e
def test_the_preview_is_served_as_an_immutable_asset(client: TestClient) -> None:
    """Checked in and served verbatim. Nothing is rendered on request, because
    an anonymous visitor must never be able to make the server compute."""

    detail = client.get(f"/api/v1/templates/{_TEMPLATE.id}").json()
    assert detail["preview"]["alt"].strip(), "alt text is required"

    response = client.get(detail["preview"]["image"])

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "immutable" in response.headers["Cache-Control"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    # The API's strict policy: the image needs no inline style, script or
    # external reference, so nothing here may relax it.
    assert response.headers["Content-Security-Policy"] == (
        "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    )
    assert response.text.startswith("<svg")
    assert "<script" not in response.text


@pytest.mark.e2e
def test_a_preview_for_an_unknown_template_is_404(client: TestClient) -> None:
    assert client.get("/api/v1/templates/nope/preview.svg").status_code == 404


@pytest.mark.e2e
def test_an_unknown_template_is_404(client: TestClient) -> None:
    assert client.get("/api/v1/templates/not-a-template").status_code == 404


@pytest.mark.e2e
def test_instantiating_without_a_session_creates_nothing(
    client: TestClient, tmp_path: Path
) -> None:
    """The whole point of splitting read from run: anonymous visitors may look,
    and looking must not be able to turn into compute."""

    before = client.get("/api/v1/projects")

    response = client.post(
        f"/api/v1/templates/{_TEMPLATE.id}/instantiate",
        json={
            "project_name": "Mine",
            "template_version": _TEMPLATE.version,
            "template_hash": _TEMPLATE.config_hash,
        },
        headers={"Idempotency-Key": "key-0001-abcd"},
    )

    # This app runs in `disabled` mode, where `require_session` yields no
    # identity rather than 401. Either way nothing is created: there is no
    # owner to stamp, and an unowned project would be invisible to every user
    # once auth is enabled.
    assert response.status_code == 409
    assert response.json()["code"] == "instantiation_requires_identity"
    assert client.get("/api/v1/projects").json() == before.json()


@pytest.mark.e2e
def test_no_project_endpoint_became_public(client: TestClient) -> None:
    """Guards the invariant the template model exists to preserve."""

    for path in (
        "/api/v1/templates",
        f"/api/v1/templates/{_TEMPLATE.id}",
    ):
        assert client.get(path).status_code == 200

    # ...and nothing project-shaped rides along with them. An ALLOWLIST, not a
    # subset check: widening what an anonymous caller sees has to be a decision
    # somebody typed here, not a side effect of adding a field upstream.
    detail = client.get(f"/api/v1/templates/{_TEMPLATE.id}").json()
    assert set(detail) == {
        "id",
        "version",
        "name",
        "description",
        "config_hash",
        "country_code",
        "target_year",
        "estimated_runtime_minutes",
        "estimated_storage_gb",
        "preview",
        "settings",
    }


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_instantiation_authenticates_before_taking_shared_admission(
    tmp_path: Path,
) -> None:
    """Anonymous is 401 even during maintenance; an authenticated mutation is
    then refused by the exclusive lease before it can create a project."""

    settings = documentation_auth_settings(tmp_path / ".sentinel")
    store = AuthStore(tmp_path / "auth.sqlite")
    seed_user(
        store,
        email="member@example.org",
        password_hash=PasswordService(max_concurrency=1).hash(DEFAULT_PASSWORD),
    )
    body = {
        "project_name": "Mine",
        "template_version": _TEMPLATE.version,
        "template_hash": _TEMPLATE.config_hash,
    }
    headers = {"Idempotency-Key": "key-maintenance-0001"}
    try:
        with duckdb_backend(tmp_path / "db") as backend:
            app = create_app(
                backend,
                control_plane=make_control_plane(tmp_path),
                auth=settings,
                auth_store=store,
            )
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as http:
                async with app.state.maintenance.exclusive():
                    anonymous = await http.post(
                        f"/api/v1/templates/{_TEMPLATE.id}/instantiate",
                        json=body,
                        headers=headers,
                    )
                assert anonymous.status_code == 401

                login = await http.post(
                    "/api/v1/auth/login",
                    json={"email": "member@example.org", "password": DEFAULT_PASSWORD},
                )
                assert login.status_code == 200

                async with app.state.maintenance.exclusive():
                    blocked = await http.post(
                        f"/api/v1/templates/{_TEMPLATE.id}/instantiate",
                        json=body,
                        headers=headers,
                    )
                assert blocked.status_code == 503
                assert blocked.json()["code"] == "maintenance_in_progress"
                assert blocked.headers.get("retry-after")
    finally:
        store.close()
