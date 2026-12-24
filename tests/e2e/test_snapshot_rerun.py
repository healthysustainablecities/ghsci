"""Tier 5 — a saved snapshot is run again from the files it keeps, offline.

The real loaders and indicators on a few streets of the bundled Las Palmas data, with
every connection refused: a re-run years later cannot count on a provider.
"""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci._hashing import sha256_file
from ghsci.api.city_snapshots import snapshots_dir
from ghsci.settings import RegionFromBounds
from ghsci.settings.examples import las_palmas_2025_reference_template
from tests._support.backends import POSTGRES_DSN_ENV, open_backend
from tests.e2e.conftest import open_workflow_client, run_workflow, seed_draft
from tests.e2e.test_city_snapshots import _save, _url
from tests.e2e.test_run_provenance import _output

pytestmark = pytest.mark.e2e

WAIT_S = 180.0


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Refuse every connection that leaves the machine; those asked for."""
    asked: list[Any] = []
    connect = socket.socket.connect

    def refuse(self: socket.socket, address: Any) -> None:
        if self.family == socket.AF_UNIX or address[0] in ("127.0.0.1", "::1"):
            return connect(self, address)
        asked.append(address)
        raise OSError("the network is off")

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        asked.append(host)
        raise socket.gaierror("the network is off")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    # So that it is this process that runs the loaders.
    monkeypatch.setattr(
        "ghsci.workflow.launchers.should_use_worker", lambda *_a, **_k: False
    )
    yield asked


@pytest.fixture(autouse=True)
def _retry_a_busy_deletion_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deletion that finds its project busy waits 30 s, most of the time
    :func:`_wait_until_deleted` allows."""
    monkeypatch.setattr("ghsci.api.deletion_service.BLOCKED_POLL_SECONDS", 1.0)


@pytest.fixture
def client(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[TestClient]:
    """On DuckDB, or the storage engine a test asks for."""
    if getattr(request, "param", "duckdb") == "duckdb":
        with open_workflow_client(tmp_path) as client:
            yield client
        return
    with open_backend("postgres", tmp_path) as backend:  # skips without a server
        names = backend._connections  # noqa: SLF001
        with open_workflow_client(
            tmp_path,
            edition="server",
            backend="postgres",
            dsn=os.environ[POSTGRES_DSN_ENV],
            schema_name=names.names["global"],
        ) as client:
            yield client


@pytest.fixture
def pid(client: TestClient) -> str:
    """A finished project over a few streets of Las Palmas."""
    project_id = str(uuid4())
    config = las_palmas_2025_reference_template(codename="lpa").model_copy(
        update={
            "region": RegionFromBounds(
                bbox=(-15.436, 28.128, -15.428, 28.136), buffer_m=500
            )
        }
    )
    seed_draft(client, project_id, config.model_dump(mode="json", by_alias=True))
    state = run_workflow(client, project_id, timeout_s=WAIT_S)
    assert state["status"] == "succeeded", state
    return project_id


def _rerun_url(pid: str, snapshot_id: str) -> str:
    return f"{_url(pid)}/{snapshot_id}/rerun"


def _settled(client: TestClient, pid: str, snapshot_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        rerun = client.get(f"{_url(pid)}/{snapshot_id}").json()["rerun"]
        if rerun is None or rerun["status"] != "running":
            return rerun  # type: ignore[no-any-return]
        time.sleep(0.1)
    raise AssertionError(rerun)


def _hidden(client: TestClient) -> list[str]:
    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    projects = plane.project_config.list_projects(visible=False)
    return [p.codename for p in projects if p.codename.startswith("rerun-")]


def _pins(client: TestClient, pid: str) -> list[Any]:
    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    catalog = plane.cache_catalog
    return [
        catalog.list_project_sources(pid, role)
        for role in ("osm", "raster_grid", "gtfs")
    ]


def _files(folder: Path) -> dict[str, str]:
    return {
        str(path.relative_to(folder)): sha256_file(path)
        for path in folder.rglob("*")
        if path.is_file()
    }


def _wait_until_deleted(client: TestClient) -> None:
    """Until the hidden projects are gone."""
    deadline = time.monotonic() + 40
    while _hidden(client):
        assert time.monotonic() < deadline, _hidden(client)
        time.sleep(0.1)


@pytest.mark.parametrize("client", ["duckdb", "postgres"], indirect=True)
def test_a_snapshot_runs_again_offline_and_touches_nothing_of_the_project(
    client: TestClient, pid: str, tmp_path: Path, offline: list[Any]
) -> None:
    saved = _save(client, pid)
    held = client.get(f"{_url(pid)}/{saved['id']}").json()
    assert held["rerun"] is None
    live = tmp_path / "artifacts" / pid
    before = _files(live)
    outputs = [
        _output(client, pid, key).id
        for key in ("data_preparation", "indicator_computation")
    ]
    pinned = _pins(client, pid)
    # Nothing the snapshot needs may come from what the project downloaded.
    assert client.delete("/api/v1/system/cache").is_success
    offline.clear()

    response = client.post(_rerun_url(pid, saved["id"]))

    assert response.status_code == 202, response.text
    assert client.get(f"{_url(pid)}/{saved['id']}").json()["rerun"]["status"] == (
        "running"
    )
    listed = client.get("/api/v1/projects").json()
    assert "rerun-" not in json.dumps(listed)
    again = client.post(_rerun_url(pid, saved["id"]))
    assert (again.status_code, again.json()["code"]) == (409, "conflict")

    rerun = _settled(client, pid, saved["id"])

    assert rerun["status"] == "succeeded", rerun
    assert offline == []
    verdicts = {row["slug"]: row["verdict"] for row in rerun["indicators"]}
    assert len(verdicts) > 40
    assert {
        slug
        for slug, verdict in verdicts.items()
        if verdict != "identical" and not slug.startswith("pop_")
    } == set()
    assert set(verdicts.values()) <= {"identical", "within_tolerance"}
    assert rerun["code_versions"] == held["code_versions"]
    assert rerun["libraries"] == []
    # The project it was of is as it was.
    assert _files(live) == before
    assert _pins(client, pid) == pinned
    assert outputs == [
        _output(client, pid, key).id
        for key in ("data_preparation", "indicator_computation")
    ]
    # And the one it ran in is gone, with its files.
    _wait_until_deleted(client)
    assert {p.name for p in (tmp_path / "artifacts").iterdir()} == {
        pid,
        "city_snapshots",
    }
    # Its results are kept with the snapshot, until that is deleted.
    store = snapshots_dir(live)
    record = json.loads((store / "reruns" / f"{saved['id']}.json").read_text())
    kept = {file["sha256"] for file in record["files"]}
    assert kept <= {path.name for path in (store / "sha256").iterdir()}
    assert client.delete(f"{_url(pid)}/{saved['id']}").status_code == 204
    assert not [p for p in store.rglob("*") if p.is_file()]


def test_a_rerun_can_be_stopped_and_one_whose_snapshot_goes_stops_itself(
    client: TestClient, pid: str
) -> None:
    saved = _save(client, pid)
    assert client.post(_rerun_url(pid, saved["id"])).status_code == 202
    assert client.delete(_rerun_url(pid, saved["id"])).status_code == 204
    assert client.get(f"{_url(pid)}/{saved['id']}").json()["rerun"] is None
    assert client.delete(_rerun_url(pid, saved["id"])).status_code == 404
    _wait_until_deleted(client)

    assert client.post(_rerun_url(pid, saved["id"])).status_code == 202
    assert client.delete(f"{_url(pid)}/{saved['id']}").status_code == 204
    _wait_until_deleted(client)


def test_a_damaged_snapshot_is_refused_and_leaves_nothing(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    saved = _save(client, pid)
    store = snapshots_dir(tmp_path / "artifacts" / pid)
    files = json.loads((store / f"{saved['id']}.json").read_text())["files"]
    (osm,) = [f for f in files if f["path"].startswith("inputs/osm/")]
    (store / "sha256" / osm["sha256"]).unlink()

    response = client.post(_rerun_url(pid, saved["id"]))

    assert (response.status_code, response.json()["code"]) == (
        409,
        "snapshot_unusable",
    )
    assert osm["path"] in response.json()["detail"]
    _wait_until_deleted(client)
    assert client.post(_rerun_url(pid, str(uuid4()))).status_code == 404


def test_a_rerun_that_fails_says_so(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = _save(client, pid)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("no such loader")

    monkeypatch.setattr("ghsci.orchestration.resolver.resolve_apply_args", broken)
    assert client.post(_rerun_url(pid, saved["id"])).status_code == 202

    rerun = _settled(client, pid, saved["id"])

    assert (rerun["status"], rerun["indicators"]) == ("failed", [])
    assert "no such loader" in rerun["error"]
    _wait_until_deleted(client)
