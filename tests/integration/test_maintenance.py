"""Tier 4 — ``DuckdbBackend.reset_project`` and online factory-reset composition.

Exercises the real two-tier + filesystem paths the Memory-backed e2e cannot:
per-project DB/artifact removal, cached-connection eviction, the in-flight 409
guards, and that a reset KEEPS config so a re-open rebuilds an empty DB.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
)
from ghsci.storage.interfaces.task import TaskWrite
from ghsci.storage.project_lease import ProjectDbLease
from ghsci.testing import make_project_config
from tests._support.workflow_plane import (
    attach_workflow_plane,
    open_running_data_preparation,
)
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
        kind="data_preparation",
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
    assert not (project_dir / "project.duckdb").exists()
    # The directory itself survives, holding only the ownership lock sidecars.
    # Deliberate: an `flock` lives on an inode, so unlinking a lock file leaves
    # its holder locking an unnamed inode while the next acquirer creates a fresh
    # one and excludes nobody — two owners, no error. The project keeps its
    # identity across a reset, so its locks must keep theirs. (And we are holding
    # the maintenance lease on one of these files as this runs.)
    assert {p.name for p in project_dir.iterdir()} <= {
        "project.duckdb.ghsci-owner.lock",
        "project.duckdb.ghsci-handoff.lock",
    }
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
def test_reset_refused_while_another_process_owns_the_project_db(
    backend: DuckdbBackend, deployment: DeploymentConfig
) -> None:
    """The ownership lease refuses the wipe, and refuses it before mutating.

    Replaces a test that blocked reset with a hand-written ``runs`` row — a
    state nothing has produced since the workflow cutover. See
    ``test_project_deletion`` for the same substitution on the delete path.
    """
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )

    held = ProjectDbLease(_resolve_project_path(deployment, pid), role="worker")
    held.acquire()
    try:
        with pytest.raises(ProjectInUseError):
            backend.reset_project(pid)
    finally:
        held.release()
    # Identity AND the global rows survive: the claim is taken before the wipe,
    # so a refusal costs nothing.
    assert backend.project_config.get_project(pid).id == pid
    assert backend.project_config.get_snapshot(snap.id).id == snap.id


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

    app = create_app(backend)
    app.state.deployment = deployment
    response = TestClient(app).post(
        "/api/v1/system/reset",
        json={"confirm": "DELETE EVERYTHING"},
    )
    assert response.status_code == 204, response.text

    assert backend.project_config.list_projects() == []
    for pid in (pid_a, pid_b):
        with pytest.raises(UnknownProjectError):
            backend.project_config.get_project(pid)
        assert not (tmp_path / "projects" / str(pid)).exists()
        assert backend.project_layers_manifest.get(pid) is None
    # Download cache emptied (root preserved).
    assert list(Path(deployment.cache.dir).iterdir()) == []


@pytest.mark.integration
def test_factory_reset_leaves_no_projects_and_re_seeds_nothing(tmp_path: Path) -> None:
    """First-run state now means an EMPTY project list.

    Reset used to re-seed the Las Palmas fixture, because a missing shared row
    would have vanished from every user's list until the next restart. Templates
    are packaged code, so a reset deployment offers the same catalog it always
    did — there is nothing to restore, and nothing to recreate unowned.
    """

    dep = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            },
        }
    )
    b = DuckdbBackend(dep)
    try:
        _seed_applied_project(b, tmp_path, codename="alpha")
        app = create_app(b)
        app.state.deployment = dep
        response = TestClient(app).post(
            "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
        )
        assert response.status_code == 204, response.text
        assert b.project_config.list_projects() == []
    finally:
        b.close()


@pytest.mark.integration
def test_factory_reset_blocked_by_live_workflow(
    backend: DuckdbBackend, deployment: DeploymentConfig, tmp_path: Path
) -> None:
    """A live workflow in the control plane refuses the system-wide wipe.

    The blocking state is now built the way production builds it — a workflow
    run plus a running phase — rather than by inserting into the legacy ``runs``
    table, which no longer has a writer and which this guard no longer reads.
    """
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    backend.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
    dl = Path(deployment.cache.dir) / "osm" / "extract.bin"
    dl.parent.mkdir(parents=True, exist_ok=True)
    dl.write_bytes(b"osm")

    app = create_app(backend, reconcile_at_startup=False)
    app.state.deployment = deployment
    attach_workflow_plane(app, tmp_path)
    open_running_data_preparation(app.state.control_plane, pid)

    response = TestClient(app).post(
        "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
    )
    assert response.status_code == 409, response.text
    # The 409 names the workflow rather than claiming "a run is in progress".
    assert "workflow" in response.json()["detail"]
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
        task_run_id=TaskId(uuid4()),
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


def _seed_computable_project(
    backend: DuckdbBackend, tmp_path: Path, *, codename: str
) -> tuple[ProjectId, Any, list[str]]:
    """An applied project seeded with just enough curated state (a grid_cell with a
    ``population_total`` observation) that the real planner finds work to schedule.
    Returns ``(pid, project_backend, schedulable_slugs)`` — the slugs a reconcile
    would plan against this state, in topological order."""
    from ghsci.indicators.planner import resolve_indicator_run_args
    from ghsci.indicators.registry import indicator_registry

    cfg = make_project_config(codename=codename)
    pid = _seed_applied_project(backend, tmp_path, codename=codename)
    # State reads the draft; make it the applied config so fingerprints match.
    backend.project_config.save_draft(
        pid,
        name=cfg.name,
        codename=cfg.codename,
        config=cfg.model_dump(mode="json"),
        create_if_absent=True,
    )
    pb = backend.open_project_backend(pid)
    pb.indicator_catalog.sync(indicator_registry.to_manifest())
    feat_id, _ftype_id, source_id, run_id = _seed_feature(pb)
    pb.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=feat_id,
                source_id=source_id,
                ingestion_run_id=run_id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=1234.0,
                valid_from=datetime.now(UTC),
            )
        ]
    )
    schedulable = resolve_indicator_run_args(cfg, pb).indicator_slugs
    assert schedulable, "seed must make at least one real indicator schedulable"
    return pid, pb, schedulable


def _seed_succeeded_result(
    pb: Any, slug: str, feat_id: Any, *, network_mode: str
) -> None:
    rs = pb.indicator_result.open_result_set(
        indicator_slug=slug,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint=f"fp-{slug}",
        code_version="t",
        network_mode=network_mode,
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


def _seed_succeeded_indicator_run(
    backend: DuckdbBackend, pid: ProjectId, cfg: Any
) -> None:
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    ir = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="indicator_computation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.complete_run(ir.id, status="succeeded", completed_at=datetime.now(UTC))


@pytest.mark.integration
def test_deleting_results_invalidates_the_projection(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    """After Maintenance deletes indicator results, the publication projection
    must stop reporting them current — the route stamps the invalidation, and
    analysis state then reads stale/missing so the next workflow recomputes."""
    from datetime import UTC, datetime
    from uuid import uuid4

    from ghsci.api.analysis_state import AnalysisStateService
    from ghsci.settings import ProjectConfig
    from ghsci.storage.interfaces.workflow import (
        PhaseOutputRow,
        PhaseRunRow,
        WorkflowRunRow,
    )
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.workflow.registry import build_default_registry

    def _impl() -> dict:
        return {
            "planner": lambda **kwargs: None,
            "launcher": lambda **kwargs: None,
            "fingerprint": lambda **kwargs: "fp",
            "output_validator": lambda **kwargs: None,
        }

    cfg = make_project_config(codename="astate-del")
    pid, pb, schedulable = _seed_computable_project(
        backend, tmp_path, codename="astate-del"
    )
    feat_id = pb.feature.list_current_features()[0].id
    for slug in schedulable:
        _seed_succeeded_result(
            pb, slug, feat_id, network_mode=cfg.street_network.profile
        )

    plane = SqliteControlPlane(tmp_path / "control.sqlite")
    try:
        registry = build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        )
        service = AnalysisStateService(
            backend,
            workflow_outputs=plane.phase_output,
            workflow_repository=plane.workflow,
            phase_registry=registry,
        )
        draft = backend.project_config.get_draft(pid)
        desired = service.compute_fingerprints(ProjectConfig.model_validate(draft))
        plane.project_config.save_draft(
            pid, name="x", codename="x", config={}, create_if_absent=True
        )
        now = datetime.now(UTC)
        workflow = plane.workflow.create_workflow(
            WorkflowRunRow(
                id=str(uuid4()),
                project_id=str(pid),
                scenario_id=None,
                scenario_key="",
                scope="required",
                start_phase=None,
                target_phase="indicator_computation",
                recompute_policy="if_changed",
                stop_after_phase=False,
                status="succeeded",
                config_snapshot_id=None,
                workflow_definition_json={"phases": []},
                workflow_definition_hash="h",
                idempotency_key=None,
                request_fingerprint=None,
                created_by="t",
                code_version="t",
                trace_context=None,
                created_at=now,
            )
        )
        for position, (key, fingerprint) in enumerate(
            (
                ("data_preparation", desired.map_layers),
                ("indicator_computation", desired.indicators),
            ),
            start=1,
        ):
            phase = PhaseRunRow(
                id=str(uuid4()),
                workflow_run_id=workflow.id,
                phase_key=key,
                phase_version=1,
                position=position * 100,
                status="succeeded",
                created_at=now,
            )
            plane.workflow.create_phases([phase])
            plane.phase_output.publish(
                PhaseOutputRow(
                    id=str(uuid4()),
                    project_id=str(pid),
                    scenario_id=None,
                    scenario_key="",
                    phase_key=key,
                    phase_version=1,
                    generation=1,
                    phase_run_id=phase.id,
                    input_fingerprint=fingerprint,
                    created_at=now,
                ),
                invalidates=[],
                now=now,
            )

        assert service.get_state(pid).indicators.status == "current"

        # What the route does: delete + stamp the invalidation.
        backend.delete_indicator_results(pid)
        plane.phase_output.invalidate_current(
            str(pid),
            "",
            "indicator_computation",
            now=datetime.now(UTC),
            reason="results_deleted",
        )

        state = service.get_state(pid)
        assert state.indicators.status == "stale"
        assert state.results.status == "missing", "nothing left to paint"
        assert state.overall_status != "current"
        assert "missing_indicator_results" in state.reasons
    finally:
        plane.close()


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
def test_delete_all_indicator_results_blocked_by_live_workflow(
    backend: DuckdbBackend, deployment: DeploymentConfig, tmp_path: Path
) -> None:
    """A workflow on ANY project refuses the cross-project results wipe.

    Exercised through the route, because that is where the guard lives now: the
    question "is anything running?" is answered from the control plane, which
    the storage backend deliberately cannot see (ADR 0003 D4).
    """
    pid = _seed_project_with_results(backend, tmp_path, codename="rc")
    other = ProjectId(uuid4())
    cfg = make_project_config(codename="busy")
    backend.project_config.save_intent(other, cfg)
    backend.project_config.create_snapshot(other, cfg, source="api", code_version="t")

    app = create_app(backend, reconcile_at_startup=False)
    app.state.deployment = deployment
    attach_workflow_plane(app, tmp_path)
    open_running_data_preparation(app.state.control_plane, other)

    response = TestClient(app).delete("/api/v1/system/indicator-results")
    assert response.status_code == 409, response.text
    # Results untouched — guard fired first.
    pb = backend.open_project_backend(pid)
    assert pb.indicator_result.find_current_succeeded_result_set(
        indicator_slug="pop_per_sqkm", scenario_id=None, network_mode=None
    )
