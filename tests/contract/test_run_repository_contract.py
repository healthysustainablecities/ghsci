"""Tier 3 — ``RunRepository.latest_succeeded`` contract (both backends).

``latest_succeeded`` identifies the run that produced the live data (newest
``succeeded``/``partial_success``); the Explore manifest uses its snapshot's
``config_hash`` to decide map freshness. Parameterized over ``[memory, duckdb]``
per the M2 architecture rule.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def backend(request: pytest.FixtureRequest, tmp_path: Any) -> Any:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend()
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        b = DuckdbBackend(deployment)
        try:
            yield b
        finally:
            b.close()


def _seed_project(backend: Any) -> tuple[ProjectId, Any]:
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    return pid, snap


def _run(
    backend: Any, pid: ProjectId, snap_id: Any, status: str, *, kind: str = "apply"
) -> Any:
    """Open a run and drive it to ``status`` (pending/running/terminal)."""
    row = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap_id,
        kind=kind,
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    if status == "pending":
        return row
    backend.run.mark_run_running(row.id, started_at=datetime.now(UTC))
    if status == "running":
        return row
    return backend.run.complete_run(
        row.id, status=status, completed_at=datetime.now(UTC), error=None
    )


@pytest.mark.contract
def test_latest_succeeded_none_when_no_succeeded_run(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    assert backend.run.latest_succeeded(pid) is None
    # A failed run + an in-flight run still yield None.
    _run(backend, pid, snap.id, "failed")
    _run(backend, pid, snap.id, "pending")
    assert backend.run.latest_succeeded(pid) is None


@pytest.mark.contract
def test_latest_succeeded_ignores_failed_and_in_flight(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    good = _run(backend, pid, snap.id, "succeeded")
    _run(backend, pid, snap.id, "failed")
    _run(backend, pid, snap.id, "running")
    latest = backend.run.latest_succeeded(pid)
    assert latest is not None
    assert latest.id == good.id


@pytest.mark.contract
def test_latest_succeeded_counts_partial_and_returns_newest(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    _run(backend, pid, snap.id, "succeeded")
    newest = _run(backend, pid, snap.id, "partial_success")
    latest = backend.run.latest_succeeded(pid)
    assert latest is not None
    assert latest.id == newest.id


@pytest.mark.contract
def test_latest_succeeded_kind_filter(backend: Any) -> None:
    """``kind="apply"`` must ignore newer succeeded runs of other kinds —
    the Explore freshness check reads the newest **ingest**, so a later
    indicator_only success must not shadow it."""
    pid, snap = _seed_project(backend)
    ingest = _run(backend, pid, snap.id, "succeeded")
    newer_indicator = _run(backend, pid, snap.id, "succeeded", kind="indicator_only")

    unfiltered = backend.run.latest_succeeded(pid)
    assert unfiltered is not None
    assert unfiltered.id == newer_indicator.id

    filtered = backend.run.latest_succeeded(pid, kind="apply")
    assert filtered is not None
    assert filtered.id == ingest.id

    only_indicator = backend.run.latest_succeeded(pid, kind="indicator_only")
    assert only_indicator is not None
    assert only_indicator.id == newer_indicator.id


@pytest.mark.contract
def test_list_for_project_kind_filter(backend: Any) -> None:
    """``list_for_project(kind=...)`` returns only that kind, newest-first —
    a failed indicator_only run must not surface as the latest apply run
    in the Explore ``data_state`` computation."""
    pid, snap = _seed_project(backend)
    apply_run = _run(backend, pid, snap.id, "succeeded")
    failed_indicator = _run(backend, pid, snap.id, "failed", kind="indicator_only")

    all_runs = backend.run.list_for_project(pid)
    assert [r.id for r in all_runs] == [failed_indicator.id, apply_run.id]

    apply_only = backend.run.list_for_project(pid, kind="apply")
    assert [r.id for r in apply_only] == [apply_run.id]

    indicator_only = backend.run.list_for_project(pid, limit=1, kind="indicator_only")
    assert [r.id for r in indicator_only] == [failed_indicator.id]
