"""Tier 5 — a saved snapshot keeps a run whole, whatever happens to the project.

Driven through the API with stub loaders and real indicators. The stub chain reads
no file, so a timetable is written into the published record the way the real loader
records one, with its bytes in the download cache.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from ghsci._hashing import sha256_file
from ghsci.api.city_snapshots import SnapshotPlan, _Wanted, save_snapshot
from ghsci.api.errors import SnapshotNotReadyError
from ghsci.storage.interfaces.cache_catalog import (
    CacheArtifactMember,
    CacheArtifactRecord,
)
from tests.e2e.conftest import run_workflow
from tests.e2e.test_indicator_run_endpoint import (
    _INDICATORS,
    _ingest,
    seed_population,
)
from tests.e2e.test_report_phase import _REPORTS
from tests.e2e.test_run_provenance import _REFRESH, _output

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(workflow_client: TestClient, stub_apply_chain: Any) -> TestClient:
    return workflow_client


@pytest.fixture
def pid(client: TestClient, tmp_path: Path) -> str:
    """A project with published results, whose record names a timetable."""
    project_id = str(uuid4())
    _ingest(client, project_id, tmp_path, metric_crs=None)
    seed_population(client, project_id)
    assert run_workflow(client, project_id, **_INDICATORS)["status"] == "succeeded"
    _record_timetable(client, project_id, tmp_path, b"timetable of 2026")
    return project_id


def _record_timetable(
    client: TestClient, pid: str, tmp_path: Path, content: bytes
) -> Path:
    folder = tmp_path / "cache" / "gtfs" / uuid4().hex
    folder.mkdir(parents=True)
    feed = folder / "feed.zip"
    feed.write_bytes(content)
    sha256 = sha256_file(feed)
    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    now = datetime.now(UTC)
    plane.cache_catalog.publish_artifact(
        CacheArtifactRecord(
            artifact_key=folder.name,
            generation_id=str(uuid4()),
            artifact_kind="raw",
            producer="gtfs",
            producer_version="1",
            landing_path=str(folder),
            input_manifest={},
            state="ready",
            size_bytes=len(content),
            created_at=now,
            verified_at=now,
            last_accessed_at=now,
            members=(CacheArtifactMember("feed.zip", sha256, len(content)),),
        )
    )
    output = _output(client, pid, "data_preparation")
    manifest = output.artifact_manifest_json
    assert manifest is not None
    manifest["provenance"]["inputs"].append(
        {
            "role": "gtfs",
            "dataset": {"title": "City buses"},
            "ingestion_run_id": str(uuid4()),
            "carried_over": False,
            "sources": {
                "feed-1": {
                    "content_sha256": sha256,
                    "source_uri": "x/a.zip",
                    "resolved_at": now.isoformat(),
                    "metadata": {},
                }
            },
            "parameters": {},
            "details": {},
            "files": [],
            "standardized_asset": None,
            "stored": {},
            "artifacts": [],
        }
    )
    plane.phase_output._con.execute(
        "UPDATE phase_outputs SET artifact_manifest_json = ? WHERE id = ?",
        (json.dumps(manifest), output.id),
    )
    return feed


def _url(pid: str) -> str:
    return f"/api/v1/projects/{pid}/city-snapshots"


def _save(client: TestClient, pid: str, label: str = "2026") -> dict[str, Any]:
    response = client.post(_url(pid), json={"label": label})
    assert response.status_code == 201, response.text
    saved: dict[str, Any] = response.json()
    return saved


def _store(tmp_path: Path, pid: str) -> Path:
    return tmp_path / "artifacts" / "city_snapshots" / pid


def _assert_whole(store: Path, snapshot_id: str) -> dict[str, dict[str, Any]]:
    """Every file the snapshot names is there and is what it says; they, by path."""
    manifest = json.loads((store / f"{snapshot_id}.json").read_text())
    for file in manifest["files"]:
        kept = store / "sha256" / file["sha256"]
        assert sha256_file(kept) == file["sha256"], file["path"]
        assert kept.stat().st_size == file["size_bytes"]
    return {file["path"]: file for file in manifest["files"]}


def test_a_snapshot_holds_results_inputs_reports_and_settings(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    state = run_workflow(client, pid, timeout_s=60, **_REPORTS)
    assert state["status"] == "succeeded", state

    saved = _save(client, pid, "  Before the new tram  ")

    assert saved["label"] == "Before the new tram"
    files = _assert_whole(_store(tmp_path, pid), saved["id"])
    assert {"results/indicator_results.parquet", "results/region.parquet"} <= set(files)
    assert "reports/en.pdf" in files
    pdf = _store(tmp_path, pid) / "sha256" / files["reports/en.pdf"]["sha256"]
    text = " ".join(" ".join(p.extract_text() for p in PdfReader(pdf).pages).split())
    assert f"Data retrieved {datetime.now(UTC):%Y-%m-%d}: " in text
    assert "Transit timetable feed-1" in text
    (feed,) = [path for path in files if path.startswith("inputs/gtfs/")]
    assert feed.endswith("-a.zip")
    assert saved["size_bytes"] == sum(
        {f["sha256"]: f["size_bytes"] for f in files.values()}.values()
    )
    manifest = json.loads((_store(tmp_path, pid) / f"{saved['id']}.json").read_text())
    assert manifest["settings"]["config"]["codename"]
    assert manifest["provenance"] == {
        key: _output(client, pid, key).artifact_manifest_json["provenance"]  # type: ignore[index]
        for key in ("indicator_computation", "data_preparation")
    }
    assert client.get(_url(pid)).json() == [saved]


def test_a_snapshot_says_what_it_holds_without_the_servers_paths(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    saved = _save(client, pid)
    # What the project does next does not change what the snapshot says.
    assert run_workflow(client, pid, **_REFRESH)["status"] == "succeeded"

    response = client.get(f"{_url(pid)}/{saved['id']}")

    assert response.status_code == 200, response.text
    held = response.json()
    assert {key: held[key] for key in saved} == saved
    assert held["target_year"] == 2024
    assert held["code_versions"]
    feed = next(i for i in held["inputs"] if i["role"] == "gtfs")
    assert feed["title"] == "Transit timetable feed-1"
    assert feed["retrieved_at"]
    files = _assert_whole(_store(tmp_path, pid), saved["id"])
    assert {f["path"]: f["sha256"] for f in held["files"]} == {
        path: file["sha256"] for path, file in files.items()
    }
    assert feed["sha256"] in {f["sha256"] for f in held["files"]}
    assert str(tmp_path) not in response.text
    assert client.get(f"{_url(pid)}/{uuid4()}").status_code == 404


def test_a_snapshot_leaves_as_one_zip(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    saved = _save(client, pid, "2026: città")
    held = client.get(f"{_url(pid)}/{saved['id']}").json()
    response = client.get(f"{_url(pid)}/{saved['id']}/export")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert "citt%C3%A0.zip" in response.headers["content-disposition"]
    bundle = zipfile.ZipFile(io.BytesIO(response.content))
    assert bundle.testzip() is None
    listed = json.loads(bundle.read("snapshot.json"))["files"]
    assert [f["sha256"] for f in listed] == [f["sha256"] for f in held["files"]]
    for file in listed:
        if file["included"]:
            assert sha256(bundle.read(file["path"])).hexdigest() == file["sha256"]
    # The buses state no licence.
    assert [f["path"][:12] for f in listed if not f["included"]] == ["inputs/gtfs/"]
    assert str(tmp_path) not in bundle.read("snapshot.json").decode()

    path = next(f["sha256"] for f in listed if f["included"])
    (_store(tmp_path, pid) / "sha256" / path).unlink()
    response = client.get(f"{_url(pid)}/{saved['id']}/export")
    assert (response.status_code, response.json()["code"]) == (409, "snapshot_unusable")


def test_a_snapshot_outlives_new_data_cleared_downloads_and_a_reset(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    saved = _save(client, pid)
    store = _store(tmp_path, pid)
    before = _assert_whole(store, saved["id"])

    for _ in range(3):  # past the two generations of result files that are kept
        assert run_workflow(client, pid, **_REFRESH)["status"] == "succeeded"
    seed_population(client, pid)
    assert run_workflow(client, pid, **_INDICATORS)["status"] == "succeeded"
    assert _assert_whole(store, saved["id"]) == before

    assert client.delete("/api/v1/system/cache").is_success
    assert not list((tmp_path / "cache").rglob("feed.zip"))
    assert client.post(f"/api/v1/projects/{pid}/reset").is_success
    assert _assert_whole(store, saved["id"]) == before
    assert client.get(_url(pid)).json() == [saved]


def test_a_missing_input_refuses_the_snapshot_by_name(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    _record_timetable(client, pid, tmp_path, b"another").write_bytes(b"replaced")

    response = client.post(_url(pid), json={"label": "2026"})

    assert response.status_code == 409
    assert response.json()["code"] == "snapshot_inputs_missing"
    assert "City buses (a.zip)" in response.json()["detail"]
    assert client.get(_url(pid)).json() == []
    assert not list((_store(tmp_path, pid) / "sha256").iterdir())


def test_results_older_than_the_data_are_not_saved(
    client: TestClient, pid: str
) -> None:
    assert run_workflow(client, pid, **_REFRESH)["status"] == "succeeded"
    response = client.post(_url(pid), json={"label": "2026"})
    assert (response.status_code, response.json()["code"]) == (
        409,
        "snapshot_not_ready",
    )


def test_a_project_without_results_has_nothing_to_save(
    client: TestClient, tmp_path: Path
) -> None:
    pid = str(uuid4())
    _ingest(client, pid, tmp_path)
    response = client.post(_url(pid), json={"label": "2026"})
    assert response.json()["code"] == "snapshot_not_ready"
    assert client.get(_url(pid)).json() == []


def test_deleting_one_snapshot_keeps_the_files_another_shares(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    first = _save(client, pid, "first")
    _record_timetable(client, pid, tmp_path, b"timetable of 2036")
    second = _save(client, pid, "second")
    assert [s["label"] for s in client.get(_url(pid)).json()] == ["second", "first"]
    store = _store(tmp_path, pid)
    whole = _assert_whole(store, second["id"])

    assert client.delete(f"{_url(pid)}/{second['id']}").status_code == 204

    kept = _assert_whole(store, first["id"])
    assert {p.name for p in (store / "sha256").iterdir()} == {
        f["sha256"] for f in kept.values()
    }
    assert len(kept) == len(whole) - 1
    assert client.delete(f"{_url(pid)}/{second['id']}").status_code == 404


def test_a_project_deleted_meanwhile_gets_no_snapshot(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts" / "p1"  # gone since the files were listed
    kept = tmp_path / "results.parquet"
    kept.write_bytes(b"results")
    plan = SnapshotPlan({}, [_Wanted("results/r", "results", found=[kept])])
    with pytest.raises(SnapshotNotReadyError):
        save_snapshot(artifacts, plan, label="2026")
    assert not [p for p in (tmp_path / "artifacts").rglob("*") if p.is_file()]


def test_a_label_is_asked_for(client: TestClient, pid: str) -> None:
    for label in ("", "   ", "x" * 121):
        assert client.post(_url(pid), json={"label": label}).status_code == 400


def test_deleting_the_project_removes_its_snapshots(
    client: TestClient, pid: str, tmp_path: Path
) -> None:
    _save(client, pid)
    service = client.app.state.deletion_service  # type: ignore[attr-defined]
    assert service.run_to_completion(pid).stage == "done"
    assert not _store(tmp_path, pid).exists()
