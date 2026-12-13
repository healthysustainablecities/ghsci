"""Tier 5 — snapshot read endpoints (cursor paging + 404 + cross-project)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.paging import walk_pages
from tests._support.workflow_plane import make_control_plane


def _payload(year: int = 2024, codename: str = "test") -> dict:
    # Complete, apply-valid config (bounds region, raster population,
    # mandatory Mode-B OSM + metadata) via the shared factory; the
    # ``target_year`` is the only knob these snapshot tests vary. ``codename`` is
    # per-project so cross-project tests don't collide on the UNIQUE column.
    return make_project_config(target_year=year, codename=codename).model_dump(
        mode="json", by_alias=True
    )


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as instance:
        yield instance


@pytest.fixture
def client(backend: Any, tmp_path: Path) -> Iterator[TestClient]:
    yield TestClient(create_app(backend, control_plane=make_control_plane(tmp_path)))


def _seed(plane: Any, project_id: str, *years: int) -> list[str]:
    """Write the snapshots these read endpoints page over.

    Straight at the repository rather than through a workflow: what is under
    test is listing, cursor paging and project isolation, and running an ingest
    to obtain a row is a slow and unrelated way to get one. Snapshot creation is
    idempotent on the config hash, which is why each one varies ``target_year``.

    Codename is derived from the project id — it is a UNIQUE identity, so
    seeding two projects in one test must not reuse it.
    """
    codename = f"snap-{project_id[:8]}"
    pid = ProjectId(UUID(project_id))
    plane.project_config.save_draft(
        pid, name=codename, codename=codename, config={}, create_if_absent=True
    )
    snapshot_ids: list[str] = []
    for year in years:
        config = ProjectConfig.model_validate(_payload(year=year, codename=codename))
        snapshot = plane.project_config.create_snapshot(
            pid, config, source="api", code_version="test"
        )
        snapshot_ids.append(str(snapshot.id))
    return snapshot_ids


@pytest.mark.e2e
def test_list_snapshots_newest_first(client: TestClient, backend: Any) -> None:
    pid = str(uuid4())
    seeded = _seed(client.app.state.control_plane, pid, 2022, 2023, 2024)
    response = client.get(f"/api/v1/projects/{pid}/snapshots")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["next_page_token"] is None
    assert body["total_estimate"] == 3
    returned = [item["id"] for item in body["items"]]
    assert returned == list(reversed(seeded))
    # config_json is omitted from the summary surface.
    assert "config_json" not in body["items"][0]


@pytest.mark.e2e
def test_list_snapshots_paginates(client: TestClient, backend: Any) -> None:
    pid = str(uuid4())
    seeded = _seed(
        client.app.state.control_plane, pid, *range(2018, 2026)
    )  # 8 snapshots
    page_a = client.get(f"/api/v1/projects/{pid}/snapshots", params={"limit": 3}).json()
    assert len(page_a["items"]) == 3
    assert page_a["next_page_token"] is not None

    page_b = client.get(
        f"/api/v1/projects/{pid}/snapshots",
        params={"limit": 3, "page_token": page_a["next_page_token"]},
    ).json()
    assert len(page_b["items"]) == 3

    page_c = client.get(
        f"/api/v1/projects/{pid}/snapshots",
        params={"limit": 3, "page_token": page_b["next_page_token"]},
    ).json()
    assert len(page_c["items"]) == 2
    assert page_c["next_page_token"] is None

    walked = [
        item["id"] for item in page_a["items"] + page_b["items"] + page_c["items"]
    ]
    assert walked == list(reversed(seeded))


@pytest.mark.e2e
def test_invalid_cursor_returns_problem_json(client: TestClient, backend: Any) -> None:
    pid = str(uuid4())
    _seed(client.app.state.control_plane, pid, 2024)
    response = client.get(
        f"/api/v1/projects/{pid}/snapshots", params={"page_token": "garbage"}
    )
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "invalid_cursor"
    assert body["request_id"]
    assert body["trace_id"]


@pytest.mark.e2e
def test_unsupported_cursor_version_returns_problem_json(
    client: TestClient, backend: Any
) -> None:
    pid = str(uuid4())
    _seed(client.app.state.control_plane, pid, 2024)
    response = client.get(
        f"/api/v1/projects/{pid}/snapshots", params={"page_token": "v0.eyJ4Ijp9"}
    )
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "cursor_version_unsupported"
    assert body["context"]["version"] == "v0"


@pytest.mark.e2e
def test_get_snapshot_returns_full_record(client: TestClient, backend: Any) -> None:
    pid = str(uuid4())
    [snapshot_id] = _seed(client.app.state.control_plane, pid, 2024)
    response = client.get(f"/api/v1/projects/{pid}/snapshots/{snapshot_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == snapshot_id
    assert body["project_id"] == pid
    assert body["config_json"]  # full payload present on the detail endpoint


@pytest.mark.e2e
def test_get_snapshot_unknown_id_returns_problem_json(
    client: TestClient, backend: Any
) -> None:
    pid = str(uuid4())
    _seed(client.app.state.control_plane, pid, 2024)
    response = client.get(f"/api/v1/projects/{pid}/snapshots/{uuid4()}")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "not_found"
    assert body["status"] == 404


@pytest.mark.e2e
def test_get_snapshot_cross_project_isolation(client: TestClient, backend: Any) -> None:
    pid_a = str(uuid4())
    pid_b = str(uuid4())
    [snapshot_a] = _seed(client.app.state.control_plane, pid_a, 2024)
    _seed(client.app.state.control_plane, pid_b, 2024)
    # Looking up A's snapshot under project B must 404, not leak.
    response = client.get(f"/api/v1/projects/{pid_b}/snapshots/{snapshot_a}")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


@pytest.mark.e2e
def test_the_link_header_walks_the_same_pages(client: TestClient, backend: Any) -> None:
    pid = str(uuid4())
    seeded = _seed(
        client.app.state.control_plane, pid, *range(2018, 2023)
    )  # 5 snapshots

    pages = walk_pages(client, f"/api/v1/projects/{pid}/snapshots", {"limit": 2})

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [item["id"] for page in pages for item in page] == list(reversed(seeded))


@pytest.mark.e2e
def test_a_page_larger_than_the_ceiling_is_refused(
    client: TestClient, backend: Any
) -> None:
    pid = str(uuid4())
    _seed(client.app.state.control_plane, pid, 2024)
    response = client.get(f"/api/v1/projects/{pid}/snapshots", params={"limit": 201})
    assert response.status_code == 400
    assert response.json()["code"] == "request_validation_failed"
