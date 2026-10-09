"""Tier 5 — §5 two-user isolation over the enforced HTTP surface.

Two admins, each owning one project; every direct project route and every
indirect-resource route answers **404, never 403** for the non-owner
(existence must not leak), while the owner is served. The direct matrix is
parameterized from ``openapi.json`` so a project route added later without an
ownership gate fails here automatically.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.passwords import PasswordService
from ghsci.storage.ids import AuthUserId, ProjectId
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp

pytestmark = pytest.mark.e2e

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[tuple[TestClient, str, str]]:
    """An enforced app with two admins A and B, each owning one project.

    Returns (client, project_a_id, project_b_id). The client is
    authenticated as A (session cookie in its jar)."""

    app = build_documentation_app(tmp_path)
    # raise_server_exceptions=False: the docs app is not wired with the full
    # workflow control plane, so an OWNER reaching certain handlers 500s. The
    # isolation property under test is the ownership gate (a non-owner 404s
    # before any handler), so surface 500s as responses rather than re-raising.
    client = TestClient(app, raise_server_exceptions=False)
    runtime = app.state.auth_runtime

    now = datetime.now(UTC)
    hasher = PasswordService(max_concurrency=1)
    ids: dict[str, str] = {}
    with runtime.store.repository() as repo:
        for label, email in (("a", "a@x.it"), ("b", "b@x.it")):
            user = repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email=email,
                email_normalized=email,
                email_verified=True,
                display_name=None,
                password_hash=hasher.hash(DEFAULT_PASSWORD),
                role="admin",
                created_at=now,
            )
            ids[label] = str(user.id)

    # Two projects, one owned by each, straight into the DuckDB tier.
    backend = app.state.backend
    project_a = ProjectId(uuid.uuid4())
    project_b = ProjectId(uuid.uuid4())
    backend.project_config.save_draft(
        project_a,
        name="A's project",
        codename="alpha",
        config={"name": "A's project", "codename": "alpha"},
        create_if_absent=True,
        owner_id=ids["a"],
    )
    backend.project_config.save_draft(
        project_b,
        name="B's project",
        codename="bravo",
        config={"name": "B's project", "codename": "bravo"},
        create_if_absent=True,
        owner_id=ids["b"],
    )

    # Log in as A (admin → pending_mfa → TOTP), leaving the session in the jar.
    login = client.post(
        "/api/v1/auth/login", json={"email": "a@x.it", "password": DEFAULT_PASSWORD}
    )
    assert login.status_code == 200 and login.json()["mfa_required"]
    enroll_and_verify_totp(client)

    yield client, str(project_a), str(project_b)
    runtime.store.close()


def _project_get_templates() -> list[str]:
    """Every GET path template under /projects/{project_id} from openapi.json."""
    schema = json.loads((_REPO_ROOT / "openapi.json").read_text())
    return [
        path
        for path, ops in schema["paths"].items()
        if "{project_id}" in path and "get" in ops
    ]


def test_owner_is_served_and_nonowner_404s_across_project_gets(
    app_client: tuple[TestClient, str, str],
) -> None:
    client, project_a, project_b = app_client
    templates = _project_get_templates()
    assert templates, "no project GET routes discovered from openapi.json"

    checked = 0
    for template in templates:
        # Fill remaining path params with throwaway values; ownership is
        # resolved from {project_id} before any sub-resource lookup, so a
        # non-owner 404s regardless of the rest.
        def _fill(pid: str, tmpl: str = template) -> str:
            path = tmpl.replace("{project_id}", pid)
            for token in ("{type_slug}", "{snapshot_id}", "{result_set_id}"):
                path = path.replace(token, "x")
            path = path.replace("{z}", "0").replace("{x}", "0").replace("{y}", "0")
            return path

        # A does not own project_b: must be 404, never 403 (existence must not
        # leak). This is the isolation invariant, and it holds regardless of
        # whether the handler behind the gate is fully wired.
        other = client.get(_fill(project_b))
        assert other.status_code == 404, (
            f"{template}: non-owner got {other.status_code}, expected 404"
        )
        # The owner is never given a 403 either (ownership passes; any 404 is a
        # missing sub-resource, any 500 is the unwired test backend).
        own = client.get(_fill(project_a))
        assert own.status_code != 403, f"{template} leaked 403 to the owner"
        checked += 1
    assert checked >= 10  # sanity: the matrix actually ran


def test_owner_is_served_a_known_route(
    app_client: tuple[TestClient, str, str],
) -> None:
    """A route with no workflow dependency (GET draft) proves the owner is
    actually served, not merely not-403."""

    client, project_a, project_b = app_client
    own = client.get(f"/api/v1/projects/{project_a}/draft")
    assert own.status_code == 200, own.text
    other = client.get(f"/api/v1/projects/{project_b}/draft")
    assert other.status_code == 404


def test_list_is_owner_scoped(app_client: tuple[TestClient, str, str]) -> None:
    client, project_a, project_b = app_client
    listing = client.get("/api/v1/projects")
    assert listing.status_code == 200
    ids = {row["project_id"] for row in listing.json()}
    assert project_a in ids
    assert project_b not in ids  # B's project never reaches A's selector


def test_create_stamps_the_authenticated_owner(
    app_client: tuple[TestClient, str, str],
) -> None:
    client, project_a, _ = app_client
    new_id = str(uuid.uuid4())
    created = client.put(
        f"/api/v1/projects/{new_id}/draft?create_if_absent=true",
        json={"name": "A's second", "codename": "gamma"},
    )
    assert created.status_code == 200, created.text
    # It appears in A's owner-scoped list → it was stamped with A's id.
    ids = {row["project_id"] for row in client.get("/api/v1/projects").json()}
    assert new_id in ids


def test_nonowner_cannot_delete(app_client: tuple[TestClient, str, str]) -> None:
    client, _, project_b = app_client
    resp = client.delete(f"/api/v1/projects/{project_b}")
    assert resp.status_code == 404  # never 403


def test_run_diagnostics_take_a_failed_phase_id_and_stay_owner_scoped(
    app_client: tuple[TestClient, str, str], tmp_path: Path
) -> None:
    """The failure view asks for the diagnostics of the PHASE that failed. With
    sign-in enforced, the run gate only knew workflow ids, so the owner got a 404
    and the view fell back to "The last run did not complete"."""
    from tests._support.workflow_plane import (
        attach_workflow_plane,
        open_running_data_preparation,
    )

    client, project_a, project_b = app_client
    plane = attach_workflow_plane(client.app, tmp_path).state.control_plane
    phase_a = open_running_data_preparation(plane, ProjectId(uuid.UUID(project_a)))
    phase_b = open_running_data_preparation(plane, ProjectId(uuid.UUID(project_b)))

    own = client.get(f"/api/v1/runs/{phase_a.id}/diagnostics")
    assert own.status_code == 200
    assert own.json()["run_available"] is True
    assert client.get(f"/api/v1/runs/{phase_b.id}/diagnostics").status_code == 404
    assert client.get(f"/api/v1/runs/{uuid.uuid4()}/diagnostics").status_code == 404
