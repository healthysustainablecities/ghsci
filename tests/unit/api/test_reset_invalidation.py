"""A wipe stops serving the wiped phase and every phase built on it.

A project reset deletes ``artifacts/`` (report PDFs included); clearing all
indicator results removes what the reports were built from. Before, both
invalidated a hard-coded list that stopped at ``indicator_computation``, so
``report_generation`` stayed current and the workspace listed PDFs that 404'd.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api.maintenance_service import invalidate_from, reset_project_data
from ghsci.storage.ids import ProjectId


class _Outputs:
    def __init__(self) -> None:
        self.invalidated: list[tuple[str, str]] = []

    def invalidate_current(
        self, project_id: str, scenario_key: str, phase_key: str, **kwargs: Any
    ) -> None:
        self.invalidated.append((phase_key, kwargs["reason"]))


def test_a_project_reset_stops_serving_its_reports() -> None:
    outputs = _Outputs()
    backend = SimpleNamespace(reset_project=lambda _pid: None)

    reset_project_data(
        backend,  # type: ignore[arg-type]
        SimpleNamespace(  # type: ignore[arg-type]
            phase_output=outputs,
            project_config=SimpleNamespace(get_project=lambda _pid: None),
        ),
        ProjectId(uuid4()),
    )

    assert outputs.invalidated == [
        ("data_preparation", "project_reset"),
        ("indicator_computation", "project_reset"),
        ("report_generation", "project_reset"),
    ]


def test_clearing_indicator_results_stops_serving_the_reports_built_on_them() -> None:
    outputs = _Outputs()

    invalidate_from(
        SimpleNamespace(phase_output=outputs),
        str(uuid4()),
        "indicator_computation",
        now=datetime.now(UTC),
        reason="results_deleted",
    )

    assert outputs.invalidated == [
        ("indicator_computation", "results_deleted"),
        ("report_generation", "results_deleted"),
    ]


@pytest.mark.parametrize("deletion_fails", [False, True])
@pytest.mark.parametrize("scope", ["project", "system"])
def test_project_http_clear_invalidates_descendants_before_deletion(
    monkeypatch: pytest.MonkeyPatch, deletion_fails: bool, scope: str
) -> None:
    from ghsci.api.auth_dependencies import require_recent_admin_gate
    from ghsci.api.maintenance_coordinator import MaintenanceCoordinator
    from ghsci.api.routes import indicator_results, system

    outputs = _Outputs()

    def delete(_pid: Any) -> int:
        assert outputs.invalidated == [
            ("indicator_computation", "results_deleted"),
            ("report_generation", "results_deleted"),
        ]
        if deletion_fails:
            raise RuntimeError("storage unavailable")
        return 1

    class Gate:
        async def run(self, func: Any, **kwargs: Any) -> Any:
            return func()

    app = FastAPI()
    app.include_router(
        indicator_results.router if scope == "project" else system.router
    )
    app.dependency_overrides[require_recent_admin_gate] = lambda: None
    app.state.maintenance = MaintenanceCoordinator()
    app.state.backend = SimpleNamespace(
        delete_indicator_results=delete, project_lifecycle=None
    )
    app.state.control_plane = SimpleNamespace(
        phase_output=outputs,
        project_config=SimpleNamespace(
            list_projects=lambda: [SimpleNamespace(id=uuid4())],
            get_project=lambda pid: SimpleNamespace(id=pid),
        ),
    )
    app.state.db_gate = Gate()
    monkeypatch.setattr(indicator_results, "assert_not_busy", lambda *args: None)
    monkeypatch.setattr(system, "assert_not_busy", lambda *args: None)
    client = TestClient(app, raise_server_exceptions=False)
    path = f"projects/{uuid4()}" if scope == "project" else "system"
    response = client.delete(f"/api/v1/{path}/indicator-results")
    assert response.status_code == (500 if deletion_fails else 204)
    assert [key for key, _ in outputs.invalidated] == [
        "indicator_computation",
        "report_generation",
    ]
