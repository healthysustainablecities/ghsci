"""Tier 4 — ``DuckdbBackend.reset_project`` / ``delete_all_projects`` + the
``maintenance_service.factory_reset`` filesystem composition.

Exercises the real two-tier + filesystem paths the Memory-backed e2e cannot:
per-project DB/artifact removal, cached-connection eviction, the in-flight 409
guards, and that a reset KEEPS config so a re-open rebuilds an empty DB.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.api import maintenance_service as svc
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
)
from ghsci.storage.interfaces.task import TaskWrite
from ghsci.testing import make_project_config
from tests.contract.test_indicator_report_serving_contract import (
    _seed_feature,
    _seed_indicator,
)


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


@pytest.fixture
def backend(deployment: DeploymentConfig) -> Iterator[DuckdbBackend]:
    b = DuckdbBackend(deployment)
    try:
        yield b
    finally:
        b.close()


def _seed_applied_project(
    backend: DuckdbBackend, data_dir: Path, *, codename: str = "test"
) -> ProjectId:
    """A project with a snapshot, a finished run + task, an opened (on-disk)
    per-project DB, and a derived-artifact file. ``codename`` must be unique per
    project (``save_intent`` enforces codename uniqueness)."""
    pid = ProjectId(uuid4())
    cfg = make_project_config(codename=codename)
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    run = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.complete_run(run.id, status="succeeded", completed_at=datetime.now(UTC))
    backend.task.bulk_insert_tasks(
        [TaskWrite(id=TaskId(uuid4()), run_id=run.id, kind="loader_step", node_ref="x")]
    )
    backend.open_project_backend(pid)  # materialises the per-project DB file
    # Materialized Explore manifest row in the GLOBAL DB (cleared on teardown).
    backend.project_layers_manifest.put(
        project_id=pid,
        version="v1",
        manifest_json={"version": "v1", "has_data": True},
    )
    artifact = data_dir / "artifacts" / str(pid) / "network" / "graph.bin"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"graph")
    return pid


@pytest.mark.integration
def test_reset_project_wipes_data_but_keeps_config(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid = _seed_applied_project(backend, tmp_path)
    project_dir = tmp_path / "projects" / str(pid)
    artifact_dir = tmp_path / "artifacts" / str(pid)
    assert project_dir.exists() and artifact_dir.exists()
    snap_id = backend.project_config.list_snapshots(pid)[0].id

    backend.reset_project(pid)

    # Identity KEPT: project row, draft/snapshots survive.
    assert backend.project_config.get_project(pid).id == pid
    assert [s.id for s in backend.project_config.list_snapshots(pid)] == [snap_id]
    # Data GONE: runs/tasks cleared, per-project DB + artifacts removed, cache evicted.
    assert backend.run.list_for_project(pid) == []
    assert pid not in backend._project_backends  # noqa: SLF001
    assert not project_dir.exists()
    assert not artifact_dir.exists()
    # Materialized Explore manifest cleared from the global DB (no orphan).
    assert backend.project_layers_manifest.get(pid) is None
    # Re-open rebuilds an empty, migrated DB (no features remain).
    reopened = backend.open_project_backend(pid)
    assert reopened.feature.list_current_features() == []


@pytest.mark.integration
def test_reset_unknown_project_raises(backend: DuckdbBackend) -> None:
    with pytest.raises(UnknownProjectError):
        backend.reset_project(ProjectId(uuid4()))


@pytest.mark.integration
def test_reset_blocked_by_in_flight_run(backend: DuckdbBackend) -> None:
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    with pytest.raises(ProjectInUseError):
        backend.reset_project(pid)
    assert backend.project_config.get_project(pid).id == pid


@pytest.mark.integration
def test_factory_reset_deletes_all_projects_and_clears_fs(
    backend: DuckdbBackend, deployment: DeploymentConfig, tmp_path: Path
) -> None:
    pid_a = _seed_applied_project(backend, tmp_path, codename="alpha")
    pid_b = _seed_applied_project(backend, tmp_path, codename="beta")
    # A cross-project download to prove the service clears it too.
    dl = Path(deployment.cache.dir) / "osm" / "extract.bin"
    dl.parent.mkdir(parents=True, exist_ok=True)
    dl.write_bytes(b"osm")
    assert len(backend.project_config.list_projects()) == 2

    svc.factory_reset(backend, deployment)

    assert backend.project_config.list_projects() == []
    for pid in (pid_a, pid_b):
        with pytest.raises(UnknownProjectError):
            backend.project_config.get_project(pid)
        assert not (tmp_path / "projects" / str(pid)).exists()
        assert backend.project_layers_manifest.get(pid) is None
    # Download cache emptied (root preserved).
    assert list(Path(deployment.cache.dir).iterdir()) == []


@pytest.mark.integration
def test_factory_reset_blocked_by_in_flight_run(
    backend: DuckdbBackend, deployment: DeploymentConfig, tmp_path: Path
) -> None:
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    dl = Path(deployment.cache.dir) / "osm" / "extract.bin"
    dl.parent.mkdir(parents=True, exist_ok=True)
    dl.write_bytes(b"osm")

    with pytest.raises(ProjectInUseError):
        svc.factory_reset(backend, deployment)
    # Guard fired BEFORE any deletion or fs clear.
    assert backend.project_config.get_project(pid).id == pid
    assert dl.exists()


def _seed_project_with_results(
    backend: DuckdbBackend, data_dir: Path, *, codename: str
) -> ProjectId:
    """A project with one succeeded indicator result set (materialises its DB)."""
    pid = _seed_applied_project(backend, data_dir, codename=codename)
    pb = backend.open_project_backend(pid)
    _seed_indicator(pb)
    feat_id, *_ = _seed_feature(pb)
    rs = pb.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="t",
    )
    pb.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=1.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    return pid


@pytest.mark.integration
def test_delete_indicator_results_keeps_features(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid = _seed_project_with_results(backend, tmp_path, codename="res")
    pb = backend.open_project_backend(pid)
    assert pb.feature.list_current_features()  # data present

    removed = backend.delete_indicator_results(pid)

    assert removed == 1
    pb = backend.open_project_backend(pid)
    assert (
        pb.indicator_result.find_current_succeeded_result_set(
            indicator_slug="pop_per_sqkm", scenario_id=None, network_mode=None
        )
        is None
    )
    # Features (ingested data) survive — only results were deleted.
    assert pb.feature.list_current_features()


@pytest.mark.integration
def test_analysis_state_recomputes_after_deleting_results(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    """After Maintenance deletes indicator results, analysis state must leave
    "current" so the reconciler recomputes. The succeeded ``indicator_only`` run
    row survives the delete, but the results it produced don't — a run-history-only
    check would report "current" forever and refuse to recompute."""
    from ghsci.api.analysis_state import AnalysisStateService

    cfg = make_project_config(codename="astate")
    pid = _seed_applied_project(backend, tmp_path, codename="astate")
    # State reads the draft; make it the applied config so fingerprints match.
    backend.project_config.save_draft(
        pid, name=cfg.name, codename=cfg.codename, config=cfg.model_dump(mode="json")
    )
    pb = backend.open_project_backend(pid)
    _seed_indicator(pb)
    feat_id, *_ = _seed_feature(pb)
    rs = pb.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="t",
        network_mode=cfg.street_network.profile,
    )
    pb.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=1.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    # A succeeded indicator_only run against the same config → indicators "current".
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    ir = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="indicator_only",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.complete_run(ir.id, status="succeeded", completed_at=datetime.now(UTC))

    state_svc = AnalysisStateService(backend)
    assert state_svc.get_state(pid).indicators.status == "current"

    backend.delete_indicator_results(pid)

    state = state_svc.get_state(pid)
    assert state.indicators.status == "missing"  # not "current" → reconciler recomputes
    assert state.overall_status != "current"
    assert "missing_indicator_results" in state.indicators.reason_codes


@pytest.mark.integration
def test_delete_indicator_results_guards(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    # 404 unknown.
    with pytest.raises(UnknownProjectError):
        backend.delete_indicator_results(ProjectId(uuid4()))
    # Draft-only project (never applied): no-op, and NO empty DB file created.
    pid = ProjectId(uuid4())
    backend.project_config.save_intent(pid, make_project_config(codename="draft"))
    assert backend.delete_indicator_results(pid) == 0
    assert not (tmp_path / "projects" / str(pid)).exists()


@pytest.mark.integration
def test_delete_all_indicator_results_clears_every_project(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid_a = _seed_project_with_results(backend, tmp_path, codename="ra")
    pid_b = _seed_project_with_results(backend, tmp_path, codename="rb")
    # A draft-only project must be skipped (no empty DB created).
    draft = ProjectId(uuid4())
    backend.project_config.save_intent(draft, make_project_config(codename="draft"))

    total = backend.delete_all_indicator_results()

    assert total == 2
    for pid in (pid_a, pid_b):
        pb = backend.open_project_backend(pid)
        assert (
            pb.indicator_result.find_current_succeeded_result_set(
                indicator_slug="pop_per_sqkm", scenario_id=None, network_mode=None
            )
            is None
        )
    assert not (tmp_path / "projects" / str(draft)).exists()


@pytest.mark.integration
def test_delete_all_indicator_results_blocked_by_in_flight(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid = _seed_project_with_results(backend, tmp_path, codename="rc")
    other = ProjectId(uuid4())
    cfg = make_project_config(codename="busy")
    backend.project_config.save_intent(other, cfg)
    snap = backend.project_config.create_snapshot(
        other, cfg, source="api", code_version="t"
    )
    backend.run.open_run(
        project_id=other,
        config_snapshot_id=snap.id,
        kind="indicator_only",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    with pytest.raises(ProjectInUseError):
        backend.delete_all_indicator_results()
    # Results untouched — guard fired first.
    pb = backend.open_project_backend(pid)
    assert pb.indicator_result.find_current_succeeded_result_set(
        indicator_slug="pop_per_sqkm", scenario_id=None, network_mode=None
    )
