"""Tier 5 — ``GET /api/v1/projects/cards``, the home page's project cards.

Each card is a project's identity plus what the home page shows at a glance:
country and year from the draft, the Overview's status, and when it last ran.
Most recent activity comes first, and a new project counts from its creation.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.interfaces.workflow import WorkflowRunRow
from ghsci.storage.sqlite.repositories.region_thumbnail import RegionThumbnail
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_phase,
    publish_data_preparation,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )


def _plane(client: TestClient) -> Any:
    return client.app.state.control_plane  # type: ignore[attr-defined]


def _create(client: TestClient, draft: dict[str, Any]) -> str:
    project_id = str(uuid4())
    resp = client.put(
        f"/api/v1/projects/{project_id}/draft?create_if_absent=true", json=draft
    )
    assert resp.status_code == 200, resp.text
    return project_id


def _complete(name: str, **overrides: Any) -> dict[str, Any]:
    return make_project_config(
        name=name, codename=name.lower(), **overrides
    ).model_dump(mode="json")


def _finished_run(client: TestClient, project_id: str, completed_at: datetime) -> None:
    plane = _plane(client)
    plane.project_config.save_draft(
        project_id, name="x", codename="x", config={}, create_if_absent=True
    )
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="indicator_computation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=completed_at - timedelta(minutes=5),
        )
    )
    plane.workflow.set_workflow_status(
        workflow.id, status="cancelled", completed_at=completed_at
    )


def _cards(client: TestClient) -> list[dict[str, Any]]:
    resp = client.get("/api/v1/projects/cards")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_a_card_carries_country_year_and_status_from_the_draft(
    client: TestClient,
) -> None:
    project_id = _create(client, _complete("Parma", target_year=2026))

    (card,) = _cards(client)

    assert card["project_id"] == project_id
    assert card["name"] == "Parma"
    assert card["country_code"] == make_project_config().country.code  # type: ignore[union-attr]
    assert card["target_year"] == 2026
    assert card["status"] == "missing"
    assert card["last_run_at"] is None
    # no study area before its data is prepared
    assert card["area_km2"] is None
    assert card["outline_path"] is None


def test_a_draft_that_is_not_yet_a_project_is_incomplete(client: TestClient) -> None:
    _create(client, {"name": "Atlas", "codename": "atlas"})

    (card,) = _cards(client)

    assert card["status"] == "incomplete"
    assert card["country_code"] is None
    assert card["target_year"] is None


def test_a_running_project_reads_as_running(client: TestClient) -> None:
    project_id = _create(client, _complete("Rome"))
    open_running_phase(_plane(client), project_id, "data_preparation")

    (card,) = _cards(client)

    assert card["status"] == "running"


def test_a_card_says_when_the_last_run_left_data_out(client: TestClient) -> None:
    whole = _create(client, _complete("Parma"))
    partial = _create(client, _complete("Turin"))
    publish_data_preparation(_plane(client), whole)
    publish_data_preparation(_plane(client), partial, warning_count=1)

    missing = {card["project_id"]: card["missing_data"] for card in _cards(client)}

    assert missing == {whole: False, partial: True}


def test_cards_put_the_most_recent_activity_first(client: TestClient) -> None:
    """A project that ran after the others were created leads; a new project
    that never ran comes before an older one that never ran, not after every
    project with a run."""
    oldest = _create(client, _complete("Turin"))
    ran = _create(client, _complete("London"))
    newest = _create(client, _complete("Milan"))
    _finished_run(client, ran, datetime.now(UTC) + timedelta(hours=1))

    cards = _cards(client)

    assert [card["project_id"] for card in cards] == [ran, newest, oldest]
    assert cards[0]["last_run_at"] is not None


def test_a_card_shows_the_study_area_its_prepared_data_covers(
    client: TestClient,
) -> None:
    project_id = _create(client, _complete("Parma"))
    output_id = publish_data_preparation(_plane(client), project_id)
    _plane(client).region_thumbnail.put(output_id, RegionThumbnail(260.8, "M0 0L9 9Z"))

    (card,) = _cards(client)

    assert card["area_km2"] == 260.8
    assert card["outline_path"] == "M0 0L9 9Z"
