from __future__ import annotations

import uuid

import pytest

from ghsci.api.models import LayerSource, RunIndicatorRequest
from ghsci.api.services.indicator_job_orchestrator import IndicatorJobOrchestrator
from ghsci.api.services.job_status import update_job_record
from ghsci.api.services.run_store import RunStore
from ghsci.db.conn import execute_read, execute_write


def _ensure_dag_tables() -> None:
    # Minimal schema needed by RunStore (Stage 1 DAG).
    execute_write(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL,
            requested_indicator_id VARCHAR NOT NULL,
            run_key VARCHAR NOT NULL,
            allow_duplicate BOOLEAN NOT NULL,
            created_at TIMESTAMP NOT NULL,
            status VARCHAR NOT NULL,
            error VARCHAR,
            context VARCHAR
        );
        """
    )
    execute_write(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            task_id VARCHAR PRIMARY KEY,
            run_id VARCHAR NOT NULL,
            indicator_id VARCHAR NOT NULL,
            job_id VARCHAR NOT NULL,
            cache_key VARCHAR NOT NULL,
            depends_on VARCHAR NOT NULL,
            spec_version INTEGER NOT NULL DEFAULT 1,
            spec VARCHAR NOT NULL,
            status VARCHAR NOT NULL,
            created_at TIMESTAMP NOT NULL,
            enqueued_at TIMESTAMP,
            started_at TIMESTAMP,
            finished_at TIMESTAMP,
            error VARCHAR
        );
        """
    )
    execute_write(
        """
        CREATE TABLE IF NOT EXISTS artifacts (
            artifact_id VARCHAR PRIMARY KEY,
            cache_key VARCHAR NOT NULL,
            indicator_id VARCHAR NOT NULL,
            created_at TIMESTAMP NOT NULL,
            outputs VARCHAR NOT NULL,
            pointer VARCHAR,
            metadata VARCHAR
        );
        """
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_submit_run_idempotent_reuses_existing_run_jobs(jobs_env, stub_indicator):
    _ensure_dag_tables()

    orchestrator = IndicatorJobOrchestrator()
    project_id = "test-project-id"
    run_context = {
        "project_name": "test-project",
        "user_config": {"crs": "EPSG:4326", "region": {"name": "test-region"}},
    }

    request = RunIndicatorRequest(
        parameters={"behavior": "success", "delay_seconds": 0},
        layers={},
        allow_duplicate=False,
        prerequisites=None,
    )

    first = await orchestrator.submit_run(
        indicator_id=stub_indicator,
        request=request,
        project_id=project_id,
        run_context=run_context,
        allow_duplicate=False,
    )

    second = await orchestrator.submit_run(
        indicator_id=stub_indicator,
        request=request,
        project_id=project_id,
        run_context=run_context,
        allow_duplicate=False,
    )

    assert first.run_id == second.run_id
    assert first.target_job_id == second.target_job_id
    assert first.jobs == second.jobs

    jobs_cnt = int(execute_read("SELECT COUNT(*) AS cnt FROM jobs").iloc[0]["cnt"])
    tasks_cnt = int(execute_read("SELECT COUNT(*) AS cnt FROM tasks").iloc[0]["cnt"])
    assert jobs_cnt == 1
    assert tasks_cnt == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_update_job_record_syncs_task_status(jobs_env, stub_indicator):
    _ensure_dag_tables()

    orchestrator = IndicatorJobOrchestrator()
    project_id = "test-project-id"
    run_context = {
        "project_name": "test-project",
        "user_config": {"crs": "EPSG:4326", "region": {"name": "test-region"}},
    }

    request = RunIndicatorRequest(
        parameters={"behavior": "success", "delay_seconds": 0},
        layers={},
        allow_duplicate=True,
        prerequisites=None,
    )

    submitted = await orchestrator.submit_run(
        indicator_id=stub_indicator,
        request=request,
        project_id=project_id,
        run_context=run_context,
        allow_duplicate=True,
    )

    job_id = submitted.target_job_id
    # Move job to cancelled; update_job_record should mirror this into tasks table.
    await update_job_record(
        job_id, status="cancelled", indicator_id=stub_indicator, error="cancel"
    )

    task_status = execute_read(
        "SELECT status FROM tasks WHERE job_id = ? LIMIT 1", (job_id,)
    ).iloc[0]["status"]
    assert task_status == "cancelled"


@pytest.mark.integration
def test_run_store_serializes_layer_source_as_dict(jobs_env):
    _ensure_dag_tables()
    store = RunStore()

    # Create a task with a LayerSource in spec; it should be JSON-serialized as a dict.
    run_id = "run-" + str(uuid.uuid4())
    store.create_or_get_run(
        run_id=run_id,
        project_id="test-project-id",
        requested_indicator_id="x",
        run_key="rk-" + run_id,
        allow_duplicate=True,
        context={},
    )

    job_id = "job-" + str(uuid.uuid4())
    # Minimal jobs row so job_id uniqueness constraints in other parts won't matter.
    execute_write(
        """
        INSERT INTO jobs (id, indicator_id, param_hash, status, project_id, created_at, started_at, finished_at, error, outputs, progress, context)
        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, NULL, NULL, NULL, '{}', 0.0, NULL)
        """,
        (job_id, "x", "ph", "queued", "test-project-id"),
    )

    store.create_task(
        task_id="task-" + str(uuid.uuid4()),
        run_id=run_id,
        indicator_id="x",
        job_id=job_id,
        cache_key="ck",
        depends_on_task_ids=[],
        spec_version=1,
        spec={
            "parameters": {},
            "layers": {
                "population": LayerSource(source_type="service", service_url="ghspop")
            },
        },
    )

    task = store.get_task_by_job_id(job_id)
    assert task is not None
    layers = (task.spec or {}).get("layers") or {}
    assert isinstance(layers.get("population"), dict)
