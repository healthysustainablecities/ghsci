"""Tier 5 — ``GET /api/v1/projects/{id}/sources`` (the Data page)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    NOW,
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
    publish_data_preparation,
)

pytestmark = pytest.mark.e2e

_RECORD = {
    "inputs": [
        {
            "role": "osm",
            "dataset": {"title": "OpenStreetMap"},
            "completed_at": "2026-12-20T10:00:00Z",
            "sources": {
                "": {
                    "source_uri": "/srv/uploads/city.osm.pbf",
                    "resolved_at": "2026-12-20T10:00:00Z",
                    "content_sha256": "ab" * 32,
                    "metadata": {},
                }
            },
            "parameters": {"source_path": "/srv/uploads/city.osm.pbf"},
            "details": {},
            "files": [],
            "raw_asset": {
                "original_name": "city.osm.pbf",
                "path": "/srv/uploads/city.osm.pbf",
                "metadata_json": {"fetched_from": "/srv/staging/city.osm.pbf"},
            },
            "standardized_asset": None,
        }
    ]
}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )


def _project(client: TestClient, *, off: tuple[str, ...] = ()) -> tuple[str, Any]:
    """A project with a settings snapshot, the metrics ``off`` switched off."""
    repo = client.app.state.control_plane.project_config  # type: ignore[attr-defined]
    pid = uuid4()
    config = make_project_config()
    if off:
        config = config.model_copy(
            update={
                "indicators": config.indicators.model_copy(
                    update={"display": dict.fromkeys(off, "off")}
                )
            }
        )
    seed_project(repo, ProjectId(pid), config)
    return str(pid), repo.create_snapshot(
        ProjectId(pid), config, source="api", code_version="t"
    )


def test_the_sources_are_those_the_published_run_recorded(client: TestClient) -> None:
    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    pid, snapshot = _project(client)
    publish_data_preparation(
        plane, pid, config_snapshot_id=str(snapshot.id), provenance=_RECORD
    )
    url = f"/api/v1/projects/{pid}/sources"
    response = client.get(url)
    assert response.status_code == 200, response.text
    body = response.json()
    osm, reference = body["sources"]
    assert osm["name"] == "OpenStreetMap"
    assert osm["files"][0]["name"] == "city.osm.pbf"
    assert reference["paper"] is True
    assert body["prepared_at"]
    assert "/srv/" not in response.text  # nothing of where the server keeps it
    held = client.get(url, headers={"If-None-Match": response.headers["etag"]})
    assert held.status_code == 304

    # A run in progress changes nothing: what it reads is not published yet.
    open_running_data_preparation(plane, ProjectId(UUID(pid)))
    assert client.get(url).json() == body


def test_a_topic_switched_off_is_not_named(client: TestClient) -> None:
    from ghsci.indicators.metrics import published_metrics

    walkability = tuple(m.key for m in published_metrics() if m.topic == "walkability")
    pid, snapshot = _project(client, off=walkability)
    publish_data_preparation(
        client.app.state.control_plane,  # type: ignore[attr-defined]
        pid,
        config_snapshot_id=str(snapshot.id),
        provenance=_RECORD,
    )
    [osm] = client.get(f"/api/v1/projects/{pid}/sources").json()["sources"]
    assert "walkability" not in osm["topics"]


def test_a_topic_switched_on_after_the_data_were_prepared_is_named(
    client: TestClient,
) -> None:
    """A run that only computes indicators publishes no new data preparation."""
    from ghsci.indicators.metrics import published_metrics

    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    walkability = tuple(m.key for m in published_metrics() if m.topic == "walkability")
    pid, before = _project(client, off=walkability)
    publish_data_preparation(
        plane, pid, config_snapshot_id=str(before.id), provenance=_RECORD
    )
    after = plane.project_config.create_snapshot(
        ProjectId(UUID(pid)), make_project_config(), source="api", code_version="t"
    )
    publish_data_preparation(
        plane,
        pid,
        config_snapshot_id=str(after.id),
        phase_key="indicator_computation",
        created_at=NOW + timedelta(hours=1),
    )
    osm, reference = client.get(f"/api/v1/projects/{pid}/sources").json()["sources"]
    assert "walkability" in osm["topics"]
    assert reference["paper"] is True


def test_without_data_or_without_a_record_no_source_is_named(
    client: TestClient,
) -> None:
    pid, snapshot = _project(client)
    url = f"/api/v1/projects/{pid}/sources"
    assert client.get(url).json() == {"prepared_at": None, "sources": None}
    publish_data_preparation(
        client.app.state.control_plane,  # type: ignore[attr-defined]
        pid,
        config_snapshot_id=str(snapshot.id),
    )
    body = client.get(url).json()
    assert body["prepared_at"] and body["sources"] is None
    assert client.get(f"/api/v1/projects/{uuid4()}/sources").status_code == 404


def test_the_project_says_whether_it_has_data(client: TestClient) -> None:
    """What the Data link is shown by: true once data are prepared, whatever became of
    the settings since, and false again when a reset deleted them."""
    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    pid, snapshot = _project(client)

    def has_data() -> bool:
        state = client.get(f"/api/v1/projects/{pid}/analysis/state").json()
        listed = client.get(f"/api/v1/projects/{pid}/sources").json()
        assert state["has_data"] is (listed["prepared_at"] is not None)
        return bool(state["has_data"])

    assert has_data() is False
    output = publish_data_preparation(
        plane, pid, config_snapshot_id=str(snapshot.id), provenance=_RECORD
    )
    assert output and has_data() is True
    # settings no run could start with
    plane.project_config.save_draft(
        ProjectId(UUID(pid)), name="x", codename="x", config={"name": "x"}
    )
    assert has_data() is True
    plane.phase_output.invalidate_current(
        pid, "", "data_preparation", reason="project_reset", now=NOW
    )
    assert has_data() is False
