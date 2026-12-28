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
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import uuid4

import osmium
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Point, box

from ghsci._hashing import sha256_file
from ghsci.api.city_snapshots import snapshots_dir
from ghsci.api.deletion_service import BLOCKED_POLL_SECONDS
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
    """Until the hidden projects are gone. A deletion that finds the run still
    stopping looks again only after ``BLOCKED_POLL_SECONDS``."""
    deadline = time.monotonic() + BLOCKED_POLL_SECONDS + 60
    while _hidden(client):
        assert time.monotonic() < deadline, _hidden(client)
        time.sleep(0.1)


@pytest.mark.parametrize("client", ["duckdb", "postgres"], indirect=True)
def test_a_snapshot_runs_again_offline_and_touches_nothing_of_the_project(
    client: TestClient, pid: str, tmp_path: Path, offline: list[Any]
) -> None:
    output = _output(client, pid, "data_preparation")
    inputs = (output.artifact_manifest_json or {})["provenance"]["inputs"]
    gtfs = next(entry for entry in inputs if entry["role"] == "gtfs")
    assert gtfs["parameters"]["service_revision"] == "boarding_2026"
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


# ---- Two snapshots compared ------------------------------------------------


def _pair_url(pid: str, older: dict[str, Any], newer: dict[str, Any]) -> str:
    return f"{_url(pid)}/{older['id']}/compared-with/{newer['id']}"


def _run_with(client: TestClient, pid: str, **changes: Any) -> None:
    """Change the project's settings and compute it."""
    draft = client.get(f"/api/v1/projects/{pid}/draft").json()
    seed_draft(client, pid, draft | changes)
    state = run_workflow(client, pid, timeout_s=WAIT_S)
    assert state["status"] == "succeeded", state


def _compared(
    client: TestClient, pid: str, older: dict[str, Any], newer: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    url = _pair_url(pid, older, newer)
    response = client.post(url)
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + WAIT_S
    while (compared := client.get(url).json())["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert compared["status"] == "succeeded", compared
    return compared, {f["slug"]: f for f in compared["figures"] if f["area"] is None}


@pytest.mark.parametrize("client", ["duckdb", "postgres"], indirect=True)
def test_the_same_results_saved_twice_have_not_changed(
    client: TestClient, pid: str, tmp_path: Path, offline: list[Any]
) -> None:
    older, newer = _save(client, pid, "then"), _save(client, pid, "now")
    assert client.get(_pair_url(pid, older, newer)).json() is None
    live = tmp_path / "artifacts" / pid
    before = _files(live)

    compared, figures = _compared(client, pid, older, newer)

    assert offline == []
    assert compared["terms"] == {
        "population": "same_release",
        "population_years": [None, None],
        "population_projected": False,
        "shared_area_pct": 100.0,
        "settings": [],
        "broken": [],
        "newer_recomputed": False,
    }
    assert compared["osm"] == []  # one extract
    assert len(figures) > 25
    for row in figures.values():
        assert row["revision"] == pytest.approx(0, abs=1e-6), row
        assert row["change"] == pytest.approx(0, abs=1e-6), row
    assert _files(live) == before
    _wait_until_deleted(client)
    # Kept until either snapshot is deleted.
    store = snapshots_dir(live)
    assert list((store / "comparisons").iterdir())
    assert client.delete(f"{_url(pid)}/{older['id']}").status_code == 204
    assert not list((store / "comparisons").iterdir())
    assert client.get(_pair_url(pid, older, newer)).status_code == 404


def test_a_new_method_is_all_revision_and_a_new_timetable_all_change(
    client: TestClient, pid: str
) -> None:
    first = _save(client, pid, "first")
    draft = client.get(f"/api/v1/projects/{pid}/draft").json()
    streets = {**draft["street_network"], "intersection_count_tolerance_m": 30.0}
    _run_with(client, pid, street_network=streets)
    method = _save(client, pid, "method")

    compared, figures = _compared(client, pid, first, method)

    assert compared["terms"]["settings"] == ["street_network"]
    row = figures["intersection_count"]
    assert row["revision"] < 0
    assert row["revision"] == row["newer_published"] - row["older_published"]
    assert {f["slug"] for f in figures.values() if abs(f["change"]) > 1e-6} == set()

    _run_with(
        client, pid, street_network=streets, sources=draft["sources"] | {"gtfs": []}
    )
    without = _save(client, pid, "no timetable")
    _, figures = _compared(client, pid, method, without)
    row = figures["pop_pct_access_500m_pt_gtfs_any_score"]
    assert (row["older_published"] is not None, row["newer"]) == (True, None)
    assert row["change"] is None
    assert figures["intersection_count"]["change"] == 0


def test_a_city_that_grew_is_compared_over_the_area_both_cover(
    client: TestClient, pid: str
) -> None:
    small = _save(client, pid, "small")
    draft = client.get(f"/api/v1/projects/{pid}/draft").json()
    region = {**draft["region"], "bbox": [-15.436, 28.126, -15.428, 28.136]}
    _run_with(client, pid, region=region)
    grown = _save(client, pid, "grown")

    compared, figures = _compared(client, pid, small, grown)

    assert compared["terms"]["shared_area_pct"] == 100.0
    assert compared["terms"]["newer_recomputed"] is True
    people = figures["region_population"]
    assert people["newer_published"] > people["newer"]
    assert {f["slug"] for f in figures.values() if abs(f["change"] or 0) > 1e-6} == (
        set()
    )

    # The other way round it is the older that is cut.
    compared, figures = _compared(client, pid, grown, small)

    assert 75 < compared["terms"]["shared_area_pct"] < 85
    assert compared["terms"]["newer_recomputed"] is False
    people = figures["region_population"]
    assert people["revision"] < 0
    assert people["change"] == pytest.approx(0, abs=1e-6)


def _without_one_restaurant(path: Path) -> Path:
    """The example's extract, one restaurant fewer."""
    source = Path(str(files("ghsci.loaders.data") / "las_palmas_2025_osm_20260728.pbf"))
    dropped = []
    path.parent.mkdir(exist_ok=True)
    header = osmium.io.Reader(str(source)).header()
    with osmium.SimpleWriter(str(path), header=header) as writer:
        for one in osmium.FileProcessor(source):
            if (
                not dropped
                and one.is_node()
                and one.tags.get("amenity") == "restaurant"
            ):
                if box(-15.435, 28.129, -15.429, 28.135).contains(
                    Point(one.lon, one.lat)
                ):
                    dropped.append(one.id)
                    continue
            writer.add(one)
    assert dropped
    return path


def test_another_population_release_breaks_the_series(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    older = _save(client, pid, "2025")
    draft = client.get(f"/api/v1/projects/{pid}/draft").json()
    other = "las_palmas_ghs_pop_e2020_r2022a.tif"
    raster = Path(str(files("ghsci.loaders.data") / other))
    population = draft["sources"]["population"]
    population["params"]["source_path"] = (
        f"package://ghsci.loaders.data/{other}@sha256:{sha256_file(raster)}"
    )
    extract = _without_one_restaurant(tmp_path / "uploads" / "newer.osm.pbf")
    osm = {**draft["sources"]["osm"], "preset": None}
    osm["params"] = {**osm["params"], "source_path": str(extract)}
    _run_with(
        client,
        pid,
        sources=draft["sources"] | {"population": population, "osm": osm},
    )
    newer = _save(client, pid, "another release")

    compared, figures = _compared(client, pid, older, newer)

    assert compared["terms"]["population"] == "break"
    assert compared["terms"]["broken"] == ["population"]
    people = figures["region_population"]
    assert (people["broken"], people["older"], people["change"]) == (
        "population",
        None,
        None,
    )
    assert people["older_published"] > 0
    assert people["newer"] > 0
    assert figures["region_area_sqkm"]["change"] == 0
    mapped = {row["layer"]: row for row in compared["osm"]}
    row = mapped.pop("restaurant")
    assert (row["added"], row["removed"]) == (0, 1)
    assert row["newer"] == row["older"] - 1
    assert mapped["streets"]["older"] > 1
    assert {(r["added"], r["removed"]) for r in mapped.values()} == {(0, 0)}


def test_a_comparison_is_one_at_a_time_and_can_be_stopped(
    client: TestClient, pid: str
) -> None:
    older, newer = _save(client, pid, "then"), _save(client, pid, "now")
    url = _pair_url(pid, older, newer)
    itself = client.post(_pair_url(pid, older, older))
    assert (itself.status_code, itself.json()["code"]) == (409, "snapshot_unusable")
    assert client.post(url).status_code == 202
    assert client.get(f"{_url(pid)}/{older['id']}").json()["rerun"] is None
    for busy in (client.post(url), client.post(_rerun_url(pid, newer["id"]))):
        assert (busy.status_code, busy.json()["code"]) == (409, "conflict")
    assert client.delete(url).status_code == 204
    assert client.get(url).json() is None
    assert client.delete(url).status_code == 404
    _wait_until_deleted(client)
    # One whose snapshot goes stops itself.
    assert client.post(url).status_code == 202
    assert client.delete(f"{_url(pid)}/{older['id']}").status_code == 204
    _wait_until_deleted(client)


@pytest.mark.parametrize("client", ["duckdb", "postgres"], indirect=True)
def test_incomplete_provenance_refuses_snapshot_before_writing(
    client: TestClient, pid: str
) -> None:
    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    for phase in ("data_preparation", "indicator_computation"):
        output = _output(client, pid, phase)
        manifest = output.artifact_manifest_json
        assert manifest and "provenance" in manifest
        for broken in ({}, {"provenance": None}, {"provenance": {}}):
            plane.phase_output._con.execute(
                "UPDATE phase_outputs SET artifact_manifest_json = ? WHERE id = ?",
                (json.dumps(broken), output.id),
            )
            response = client.post(_url(pid), json={"label": "incomplete"})
            assert (response.status_code, response.json()["code"]) == (
                409,
                "snapshot_not_ready",
            )
        plane.phase_output._con.execute(
            "UPDATE phase_outputs SET artifact_manifest_json = ? WHERE id = ?",
            (json.dumps(manifest), output.id),
        )
    assert client.get(_url(pid)).json() == []
    assert _save(client, pid)["id"]
