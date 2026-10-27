"""Tier 2 — Schemathesis follows every paged list's ``next`` link.

``test_contract_conformance`` sends each operation one request at a time, without
a session, so behind every paged list it reaches only the 401. Paging is a
conversation: a page names the next one, and the next must be one the contract
describes. Here Schemathesis's state machine runs over each paged operation with
an administrator's session and more rows than a small page holds, following the
OpenAPI ``next`` link the operation documents (``next_page_token`` back into
``page_token``, the path and the filters carried). Every answer is checked
against the contract, as in ``test_contract_conformance``, and against three
paging properties:

- the ``Link`` header and ``next_page_token`` name the same next page, and the
  last page names none;
- no page holds more than the ``limit`` it was asked for;
- a page reached by following ``next`` repeats nothing from the page before it.

One machine per operation: each is then its own entry point, which Schemathesis
grants only to a list without path parameters when it can choose.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import schemathesis
from hypothesis import HealthCheck, Phase, settings
from schemathesis.checks import CheckContext
from schemathesis.core.parameters import ParameterLocation
from schemathesis.generation.stateful.state_machine import StepInput, StepOutput

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.storage.ids import AuthInviteId, ProjectId, new_row_id
from ghsci.storage.interfaces.identity import AccessRequest
from ghsci.storage.interfaces.incident import FailureEnvelope, IncidentWrite
from ghsci.storage.interfaces.workflow import WorkflowRunRow
from ghsci.testing import make_project_config
from tests._support.auth_http import accept_invite, enroll_and_verify_totp
from tests._support.conformance import CHECKS
from tests._support.indicator_results import seed_grid_result_set
from tests._support.workflow_plane import attach_workflow_plane

pytestmark = pytest.mark.unit

#: More rows than a default page of records holds (50), so a first page names
#: a next one unless Schemathesis asks for a page of more than this.
_ROWS = 60
_T0 = datetime(2026, 9, 1, 9, 0, tzinfo=UTC)
_NEXT = re.compile(r'<(?P<target>[^>]*)>\s*;\s*rel="next"')

_PAGED = [
    "list_access_requests",
    "list_invites",
    "list_snapshots",
    "list_project_incidents",
    "list_run_incidents",
    "get_indicator_result_values",
]

#: The values page holds up to 50 000, so a first page names a next one only
#: when Schemathesis asks for fewer values than there are. More of them, and
#: twice the scenarios, make that a matter of course rather than luck.
_VALUES = 2_000
_SCENARIOS = {"get_indicator_result_values": 30}


@dataclass(frozen=True)
class _Seeded:
    app: Any
    cookie: str
    parameters: dict[str, str]


@pytest.fixture
def seeded(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[_Seeded]:
    """An administrator who owns a project with ``_ROWS`` of everything."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(tmp_path))
    app = attach_workflow_plane(build_documentation_app(tmp_path), tmp_path)
    client = TestClient(app)
    assert bootstrap_main(["--email", "admin@example.org"]) == 0
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
    assert match
    accept_invite(client, match.group(1))
    enroll_and_verify_totp(client)
    admin_id = client.get("/api/v1/auth/me").json()["id"]

    _seed_identity(app)
    pid = ProjectId(uuid4())
    run_id = _seed_project(app, pid, owner_id=admin_id)
    rsid, _ = seed_grid_result_set(
        app.state.backend.open_project_backend(pid),
        [float(n) for n in range(_VALUES)],
    )
    cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
    yield _Seeded(
        app=app,
        cookie=cookie,
        parameters={
            "project_id": str(pid),
            "run_id": run_id,
            "result_set_id": str(rsid),
        },
    )
    app.state.backend.close()


def _seed_identity(app: Any) -> None:
    now = datetime.now(UTC)
    with app.state.auth_runtime.store.repository() as repo:
        for n in range(_ROWS):
            email = f"person{n}@example.org"
            repo.admit_access_request(
                AccessRequest(
                    id=str(new_row_id()),
                    email=email,
                    email_normalized=email,
                    created_at=_T0 + timedelta(minutes=n),
                ),
                max_pending=500,
            )
            repo.create_invite(
                invite_id=AuthInviteId(new_row_id()),
                email_normalized=f"guest{n}@example.org",
                token_hash=f"hash-{n}",
                role="member",
                purpose="invite",
                invited_by=None,
                created_at=now + timedelta(minutes=n + 1),
                expires_at=now + timedelta(days=7),
            )


def _seed_project(app: Any, pid: ProjectId, *, owner_id: str) -> str:
    """The project, its snapshots, and a failed run with ``_ROWS`` incidents."""
    backend = app.state.backend
    plane = app.state.control_plane
    codename = f"paging-{str(pid)[:8]}"
    for store in (backend.project_config, plane.project_config):
        store.save_draft(
            pid,
            name=codename,
            codename=codename,
            config={},
            create_if_absent=True,
            owner_id=owner_id,
        )
    for n in range(_ROWS):
        # A snapshot is idempotent on its config, so each one differs.
        backend.project_config.create_snapshot(
            pid,
            make_project_config(codename=codename, buffer_m=10.0 * n),
            source="api",
            code_version="test",
        )
    run_id = str(uuid4())
    plane.workflow.create_workflow(
        WorkflowRunRow(
            id=run_id,
            project_id=str(pid),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="failed",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by=owner_id,
            code_version="test",
            trace_context=None,
            created_at=_T0,
        )
    )
    for n in range(_ROWS):
        backend.incident.record(
            IncidentWrite.from_envelope(
                FailureEnvelope(
                    incident_id=str(uuid4()),
                    error_code="db_invalidated",
                    severity="error",
                    retryable=False,
                    database_invalidated=False,
                    component="loader.sample_points",
                    operation="execute",
                    user_message="A step failed.",
                    technical_summary="seeded",
                    runtime_versions={},
                    diagnostic_context={},
                    occurred_at=_T0 + timedelta(seconds=n // 2),
                ),
                project_id=str(pid),
                run_id=run_id,
                code_version="test",
            )
        )
    return run_id


# --- the paging checks -----------------------------------------------------


def _entries(response: schemathesis.Response) -> list[str] | None:
    """The page's entries, by identity: list items by id, values by feature."""
    if response.status_code != 200:
        return None
    body = response.json()
    if "items" in body:
        return [str(item["id"]) for item in body["items"]]
    if isinstance(body.get("values"), dict):
        return list(body["values"])
    return None


def link_names_the_next_page(
    ctx: CheckContext, response: schemathesis.Response, case: schemathesis.Case
) -> bool | None:
    if response.status_code != 200 or "next_page_token" not in response.json():
        return None
    token = response.json()["next_page_token"]
    match = _NEXT.search(response.headers.get("link", [""])[0])
    if token is None:
        assert match is None, "the last page still names a next one"
        return None
    assert match is not None, "next_page_token without a Link rel=next"
    # Against the request as it went out, blank values included: what the next
    # link must repeat is the query on the wire, not the case it was made from.
    target = urlsplit(match["target"])
    sent = urlsplit(str(response.request.url))
    assert target.path == sent.path
    linked = parse_qs(target.query, keep_blank_values=True)
    assert linked.pop("page_token") == [token]
    asked = parse_qs(sent.query, keep_blank_values=True)
    for name in ("page_token", "cursor"):
        asked.pop(name, None)
    assert linked == asked, "the next page asks something else"
    return None


def page_holds_no_more_than_its_limit(
    ctx: CheckContext, response: schemathesis.Response, case: schemathesis.Case
) -> bool | None:
    entries = _entries(response)
    limit = (case.query or {}).get("limit")
    if entries is not None and isinstance(limit, int):
        assert len(entries) <= limit, f"{len(entries)} entries for limit={limit}"
    return None


def _machine(seeded: _Seeded, operation: str, followed: list[str]) -> Any:
    """``followed`` collects the id of every page reached by a ``next`` link."""
    schema = schemathesis.openapi.from_asgi("/openapi.json", seeded.app)
    schema.config.update(headers={"Cookie": seeded.cookie})
    workflow = schema.include(operation_id=operation).as_state_machine()

    class Paging(workflow):  # type: ignore[misc, valid-type]
        def setup(self) -> None:
            self.pages: dict[str, list[str]] = {}

        def before_call(self, case: schemathesis.Case) -> None:
            # The seeded rows' ids, where a random id would only find a 404.
            # The query stays generated: limits, filters and bad tokens alike.
            for name in case.path_parameters or {}:
                if name in seeded.parameters:
                    case.path_parameters[name] = seeded.parameters[name]
            # A values page holds 50 000 unless asked, more than the seeded
            # set, so a case that names no limit asks for a quarter of it.
            if operation == "get_indicator_result_values":
                case.query = {"limit": _VALUES // 4, **(case.query or {})}

        def step(self, input: StepInput) -> StepOutput:
            output: StepOutput = super().step(input)
            entries = _entries(output.response)
            if entries is None:
                return output
            via_next = input.transition is not None and any(
                location == ParameterLocation.QUERY and name == "page_token"
                for location, name in input.applied_parameters
            )
            if via_next:
                assert input.transition is not None
                before = self.pages.get(input.transition.parent_id, [])
                repeated = set(before) & set(entries)
                assert not repeated, f"the next page repeats {sorted(repeated)}"
                followed.append(output.case.id)
            self.pages[output.case.id] = entries
            return output

        def validate_response(
            self, response: Any, case: Any, additional_checks: Any = None, **kwargs: Any
        ) -> None:
            case.validate_response(
                response,
                checks=[
                    *CHECKS,
                    link_names_the_next_page,
                    page_holds_no_more_than_its_limit,
                ],
            )

    return Paging


@pytest.mark.parametrize("operation", _PAGED)
def test_following_next_pages_through_the_list(seeded: _Seeded, operation: str) -> None:
    followed: list[str] = []
    machine = _machine(seeded, operation, followed)
    machine.run(
        settings=settings(
            max_examples=_SCENARIOS.get(operation, 15),
            stateful_step_count=6,
            deadline=None,
            derandomize=True,
            phases=[Phase.generate],
            suppress_health_check=list(HealthCheck),
        )
    )
    # The point of the exercise: some page was reached through its ``next`` link.
    assert followed, f"{operation}: no next link was followed"
