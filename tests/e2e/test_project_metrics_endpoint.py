"""``GET /api/v1/projects/{id}/metrics``: the published metrics with this
project's shown / hidden choice resolved from its draft."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.indicators.metrics import metrics_needing_timetables
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane
from tests.unit.test_published_metrics import HIDDEN_BY_DEFAULT

pytestmark = pytest.mark.e2e

DAILY_LIVING = "sp_daily_living_score"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        yield TestClient(app, raise_server_exceptions=False)


def _project(client: TestClient, draft: dict[str, object] | None = None) -> str:
    pid = str(uuid4())
    body = {"name": "Metrics", "codename": f"m-{pid[:8]}", **(draft or {})}
    put = client.put(f"/api/v1/projects/{pid}/draft?create_if_absent=true", json=body)
    assert put.status_code in (200, 201), put.text
    return pid


def _items(client: TestClient, pid: str) -> dict[str, dict[str, object]]:
    response = client.get(f"/api/v1/projects/{pid}/metrics")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return {item["key"]: item for item in response.json()["items"]}


def test_defaults_hide_the_reviewed_set(client: TestClient) -> None:
    items = _items(client, _project(client))
    assert {
        k for k, v in items.items() if v["display"] == "hidden"
    } == HIDDEN_BY_DEFAULT
    assert all(v["display"] == v["default_display"] for v in items.values())
    assert {k for k, v in items.items() if v["needs_timetables"]} == set(
        metrics_needing_timetables()
    )


def test_order_matches_the_catalog(client: TestClient) -> None:
    pid = _project(client)
    catalog = [m["key"] for m in client.get("/api/v1/catalog/metrics").json()["items"]]
    assert list(_items(client, pid)) == catalog


def test_the_projects_choice_beats_the_default(client: TestClient) -> None:
    pid = _project(client, {"indicators": {"display": {DAILY_LIVING: "hidden"}}})
    items = _items(client, pid)
    assert items[DAILY_LIVING]["display"] == "hidden"
    assert items[DAILY_LIVING]["default_display"] == "shown"
    assert items["sp_walkability_index"]["display"] == "shown"


def test_unknown_key_in_the_draft_is_ignored(client: TestClient) -> None:
    pid = _project(client, {"indicators": {"display": {"gone_metric": "hidden"}}})
    items = _items(client, pid)
    assert "gone_metric" not in items
    assert items[DAILY_LIVING]["display"] == "shown"


def test_unknown_project_is_404(client: TestClient) -> None:
    response = client.get(f"/api/v1/projects/{uuid4()}/metrics")
    assert response.status_code == 404
