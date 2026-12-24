"""Tier 5 — §5 two-user isolation over the enforced HTTP surface.

Two admins, each owning one project; every direct project route and every
indirect-resource route answers **404, never 403** for the non-owner
(existence must not leak), while the owner is served. The direct matrix is
parameterized from ``openapi.json`` so a project route added later without an
ownership gate fails here automatically.

Every test runs twice: as A's browser session, and as A's personal access
token (§4.10) with both scopes. The token is A narrowed — the same owner
rules, and on an operation no scope names one refusal whatever the project,
so a refusal cannot say whether B's project exists either.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.api.token_scopes import TOKEN_ROUTE_SCOPES
from ghsci.auth.passwords import PasswordService
from ghsci.storage.ids import AuthUserId, ProjectId
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp
from tests._support.route_policy import Credential

pytestmark = pytest.mark.e2e

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(params=list(Credential), ids=lambda c: c.value)
def credential(request: pytest.FixtureRequest) -> Credential:
    value: Credential = request.param
    return value


@pytest.fixture
def app_client(
    tmp_path: Path, credential: Credential
) -> Iterator[tuple[TestClient, str, str]]:
    """An enforced app with two admins A and B, each owning one project.

    Returns (client, project_a_id, project_b_id). The client is A: its session
    cookie in the jar, or — for the token run — no cookie at all and A's
    access token on every request."""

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

    # Two projects, one owned by each, straight into the control plane.
    plane = app.state.control_plane
    project_a = ProjectId(uuid.uuid4())
    project_b = ProjectId(uuid.uuid4())
    plane.project_config.save_draft(
        project_a,
        name="A's project",
        codename="alpha",
        config={"name": "A's project", "codename": "alpha"},
        create_if_absent=True,
        owner_id=ids["a"],
    )
    plane.project_config.save_draft(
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

    if credential is Credential.TOKEN:
        created = client.post(
            "/api/v1/auth/tokens",
            json={"name": "isolation", "scopes": ["projects:read", "workflows:run"]},
        )
        assert created.status_code == 201, created.text
        client = TestClient(
            app,
            raise_server_exceptions=False,
            headers={"Authorization": f"Bearer {created.json()['token']}"},
        )

    yield client, str(project_a), str(project_b)
    runtime.store.close()


def _token_reaches(method: str, template: str) -> bool:
    return (method, template) in TOKEN_ROUTE_SCOPES


def _is_token(client: TestClient) -> bool:
    return "authorization" in client.headers


def _assert_refused_alike(
    client: TestClient, method: str, mine: str, theirs: str
) -> None:
    """A token on an operation no scope names: one 403 for A's project and B's,
    byte for byte, so the refusal says nothing about whether either exists."""

    own = client.request(method, mine)
    other = client.request(method, theirs)
    assert own.status_code == other.status_code == 403
    assert own.json()["code"] == other.json()["code"] == "token_not_accepted"
    per_request = {"request_id", "trace_id"}
    assert {k: v for k, v in own.json().items() if k not in per_request} == {
        k: v for k, v in other.json().items() if k not in per_request
    }


def _project_operations() -> list[tuple[str, str]]:
    """Every (METHOD, path template) under /projects/{project_id} in openapi.json."""
    schema = json.loads((_REPO_ROOT / "openapi.json").read_text())
    return [
        (method.upper(), path)
        for path, ops in schema["paths"].items()
        if "{project_id}" in path and path.startswith("/api/v1/projects/")
        for method in ops
        if method in {"get", "post", "put", "patch", "delete"}
    ]


def test_owner_is_served_and_nonowner_404s_across_project_operations(
    app_client: tuple[TestClient, str, str],
) -> None:
    client, project_a, project_b = app_client
    operations = _project_operations()
    assert operations, "no project routes discovered from openapi.json"

    checked = 0
    for method, template in operations:
        # Fill remaining path params with throwaway values; ownership is
        # resolved from {project_id} before any sub-resource lookup and before
        # the body is read, so a non-owner 404s regardless of the rest.
        def _fill(pid: str, tmpl: str = template) -> str:
            path = re.sub(r"\{(?!project_id)\w+\}", "0", tmpl)
            return path.replace("{project_id}", pid)

        if _is_token(client) and not _token_reaches(method, template):
            _assert_refused_alike(client, method, _fill(project_a), _fill(project_b))
            checked += 1
            continue
        # A does not own project_b: must be 404, never 403 (existence must not
        # leak). This is the isolation invariant, and it holds regardless of
        # whether the handler behind the gate is fully wired.
        # A body, for the one route that reads it before it checks the owner
        # (the draft save, whose create path cannot ride the route gate).
        body = None if method == "GET" else {"name": "x", "codename": "x"}
        other = client.request(method, _fill(project_b), json=body)
        assert other.status_code == 404, (
            f"{method} {template}: non-owner got {other.status_code}, expected 404"
        )
        if method == "GET":
            # The owner is never given a 403 either (ownership passes; any 404
            # is a missing sub-resource, any 500 is the unwired test backend).
            own = client.get(_fill(project_a))
            assert own.status_code != 403, f"{template} leaked 403 to the owner"
        checked += 1
    assert checked >= 40  # sanity: the matrix actually ran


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


def test_cards_are_owner_scoped(
    app_client: tuple[TestClient, str, str], tmp_path: Path
) -> None:
    from tests._support.workflow_plane import attach_workflow_plane

    client, project_a, project_b = app_client
    attach_workflow_plane(client.app)
    cards = client.get("/api/v1/projects/cards")
    assert cards.status_code == 200, cards.text
    ids = {row["project_id"] for row in cards.json()}
    assert project_a in ids
    assert project_b not in ids


def test_a_copy_belongs_to_its_caller_and_only_their_projects_copy(
    app_client: tuple[TestClient, str, str],
) -> None:
    client, project_a, project_b = app_client
    if _is_token(client):
        # No scope creates a project: a copy is refused alike for any source.
        _assert_refused_alike(
            client,
            "POST",
            f"/api/v1/projects/{project_a}/duplicate",
            f"/api/v1/projects/{project_b}/duplicate",
        )
        return
    copy_id = str(uuid.uuid4())
    theirs = client.post(
        f"/api/v1/projects/{project_b}/duplicate",
        json={"project_id": copy_id, "name": "Not mine"},
    )
    assert theirs.status_code == 404, theirs.text  # B's project is not disclosed

    mine = client.post(
        f"/api/v1/projects/{project_a}/duplicate",
        json={"project_id": copy_id, "name": "Mine (copy)"},
    )
    assert mine.status_code == 201, mine.text
    ids = {row["project_id"] for row in client.get("/api/v1/projects").json()}
    assert copy_id in ids


def test_create_stamps_the_authenticated_owner(
    app_client: tuple[TestClient, str, str],
) -> None:
    client, project_a, _ = app_client
    new_id = str(uuid.uuid4())
    if _is_token(client):
        # No scope creates or edits a project: the same refusal for a new id
        # as for A's own.
        _assert_refused_alike(
            client,
            "PUT",
            f"/api/v1/projects/{project_a}/draft",
            f"/api/v1/projects/{new_id}/draft?create_if_absent=true",
        )
        return
    created = client.put(
        f"/api/v1/projects/{new_id}/draft?create_if_absent=true",
        json={"name": "A's second", "codename": "gamma"},
    )
    assert created.status_code == 200, created.text
    # It appears in A's owner-scoped list → it was stamped with A's id.
    ids = {row["project_id"] for row in client.get("/api/v1/projects").json()}
    assert new_id in ids


def test_a_draft_save_refuses_anothers_project_as_it_refuses_an_unknown_one(
    app_client: tuple[TestClient, str, str],
) -> None:
    """Update-only (no ``create_if_absent``): the two 404s are the same answer,
    so the save does not say that an id names someone else's project."""
    client, _, project_b = app_client
    if _is_token(client):
        return  # no scope saves a draft: covered by the 403 above
    unknown = str(uuid.uuid4())
    body = {"name": "x", "codename": "x"}
    theirs = client.put(f"/api/v1/projects/{project_b}/draft", json=body)
    absent = client.put(f"/api/v1/projects/{unknown}/draft", json=body)
    assert theirs.status_code == absent.status_code == 404
    shapes = [
        json.dumps(
            {k: v for k, v in r.json().items() if k not in {"request_id", "trace_id"}},
            sort_keys=True,
        ).replace(project_id, "<id>")
        for r, project_id in ((theirs, project_b), (absent, unknown))
    ]
    assert shapes[0] == shapes[1]


def test_nonowner_cannot_delete(app_client: tuple[TestClient, str, str]) -> None:
    client, project_a, project_b = app_client
    if _is_token(client):
        _assert_refused_alike(
            client,
            "DELETE",
            f"/api/v1/projects/{project_a}",
            f"/api/v1/projects/{project_b}",
        )
        return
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
    plane = attach_workflow_plane(client.app).state.control_plane
    phase_a = open_running_data_preparation(plane, ProjectId(uuid.UUID(project_a)))
    phase_b = open_running_data_preparation(plane, ProjectId(uuid.UUID(project_b)))

    own = client.get(f"/api/v1/runs/{phase_a.id}/diagnostics")
    assert own.status_code == 200
    assert own.json()["run_available"] is True
    assert client.get(f"/api/v1/runs/{phase_b.id}/diagnostics").status_code == 404
    assert client.get(f"/api/v1/runs/{uuid.uuid4()}/diagnostics").status_code == 404


def test_a_run_on_another_owners_project_is_not_found(
    app_client: tuple[TestClient, str, str], tmp_path: Path
) -> None:
    """Starting and cancelling work go through the same owner gate: B's
    project and B's workflow run are 404 to A, whichever credential A holds."""
    from tests._support.workflow_plane import (
        attach_workflow_plane,
        open_running_data_preparation,
    )

    client, _, project_b = app_client
    plane = attach_workflow_plane(client.app).state.control_plane
    phase_b = open_running_data_preparation(plane, ProjectId(uuid.UUID(project_b)))

    started = client.post(f"/api/v1/projects/{project_b}/workflow-runs", json={})
    assert started.status_code == 404, started.text
    cancel = client.post(f"/api/v1/workflow-runs/{phase_b.workflow_run_id}/cancel")
    assert cancel.status_code == 404, cancel.text
    if _is_token(client):
        return
    # B's run is refused as a run that does not exist is: the answer does not
    # carry B's project id.
    from ghsci.storage.interfaces.incident import IncidentWrite

    incident = plane.incident.record(
        IncidentWrite(
            id=str(uuid.uuid4()),
            project_id=project_b,
            occurred_at=datetime.now(UTC),
            severity="error",
            error_code="internal_error",
            component="test",
            operation="test",
            user_message="m",
            technical_summary="s",
            retryable=False,
            database_invalidated=False,
            code_version="test",
        )
    )
    for theirs, absent in (
        (f"/api/v1/incidents/{incident.id}", f"/api/v1/incidents/{uuid.uuid4()}"),
        (
            f"/api/v1/workflow-runs/{phase_b.workflow_run_id}",
            f"/api/v1/workflow-runs/{uuid.uuid4()}",
        ),
        (
            f"/api/v1/runs/{phase_b.id}/diagnostics",
            f"/api/v1/runs/{uuid.uuid4()}/diagnostics",
        ),
    ):
        refused, unknown = client.get(theirs).json(), client.get(absent).json()
        assert refused["status"] == 404
        assert project_b not in json.dumps(refused)
        per_request = {"request_id", "trace_id"}
        assert {k: v for k, v in refused.items() if k not in per_request} == {
            k: v for k, v in unknown.items() if k not in per_request
        }


def test_a_raster_key_is_resolved_in_the_requested_project_only(
    app_client: tuple[TestClient, str, str], tmp_path: Path
) -> None:
    """A raster key names a file in one project's directory: B's key asked for
    under A's path — A authorised, B not — is 404, while A's own file is served."""
    from types import SimpleNamespace

    from ghsci.launch.run_launcher import resolve_paths
    from ghsci.settings import DeploymentConfig
    from tests.integration.test_rasters_api import _write

    client, project_a, project_b = app_client
    client.app.state.deployment = DeploymentConfig(  # type: ignore[attr-defined]
        storage={"data_dir": str(tmp_path / "data")}
    )
    key = "ab" * 32

    def place(pid: str) -> None:
        root = resolve_paths(SimpleNamespace(app=client.app), ProjectId(pid))
        _write(root.artifact_root, key)

    place(project_b)
    mine = f"/api/v1/projects/{project_a}/rasters/{key}"
    assert client.get(f"{mine}.json").status_code == 404
    assert client.get(f"{mine}/3/1/1.png").status_code == 404
    theirs = f"/api/v1/projects/{project_b}/rasters/{key}"
    assert client.get(f"{theirs}.json").status_code == 404  # not A's to read

    place(project_a)
    assert client.get(f"{mine}.json").status_code == 200
