from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Dict

import duckdb
import pytest
import pytest_asyncio

from ghsci.api.models import DataType, ParameterSchema
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.job_stream import job_stream
from ghsci.db.conn import db_manager
from ghsci.spatial.indicators import registry
from ghsci.spatial.indicators.registry import indicator

JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id VARCHAR PRIMARY KEY,
    indicator_id VARCHAR,
    param_hash VARCHAR,
    status VARCHAR,
    project_id VARCHAR,
    created_at TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    error VARCHAR,
    outputs VARCHAR,
    progress FLOAT,
    context VARCHAR
);
"""

JOB_LOGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_logs (
    id VARCHAR PRIMARY KEY,
    job_id VARCHAR,
    log_path VARCHAR,
    created_at TIMESTAMP
);
"""

PROJECTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id VARCHAR PRIMARY KEY,
    name VARCHAR,
    description VARCHAR,
    created_at TIMESTAMP
);
"""


@pytest.fixture
def jobs_env(tmp_path, monkeypatch):
    """Provide isolated DuckDB + output directories for job lifecycle tests."""

    db_path = tmp_path / "jobs.duckdb"
    output_dir = tmp_path / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    conn = duckdb.connect(str(db_path))
    conn.execute(JOBS_SCHEMA)
    conn.execute("DELETE FROM jobs")
    conn.execute(JOB_LOGS_SCHEMA)
    conn.execute("DELETE FROM job_logs")
    conn.execute(PROJECTS_SCHEMA)
    conn.execute("DELETE FROM projects")
    conn.execute(
        "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
        (
            "test-project-id",
            "test-project",
            "Test project",
        ),
    )
    conn.close()

    # Ensure JobStore talks to the isolated database
    monkeypatch.setattr("ghsci.settings.core_config.get_db_url", lambda: str(db_path))

    # Job outputs + logs live under the temp output directory
    project_root = tmp_path / "projects"
    project_dir = project_root / "test-project"
    project_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("ghsci.settings.loader.get_output_dir", lambda: output_dir)
    monkeypatch.setattr("ghsci.utils.paths.get_output_dir", lambda: output_dir)
    monkeypatch.setattr(
        "ghsci.settings.loader.get_project_region_name", lambda: "test-region"
    )
    monkeypatch.setattr(
        "ghsci.settings.loader.get_active_project", lambda: "test-project-id"
    )
    monkeypatch.setattr(
        "ghsci.settings.loader.get_active_project_name", lambda: "test-project"
    )
    monkeypatch.setattr("ghsci.settings.loader.get_project_dir", lambda: project_dir)
    monkeypatch.setattr("ghsci.settings.loader.get_projects_root", lambda: project_root)

    # Reset shared DB connection so it reinitializes with the new path
    db_manager.close()
    yield {"db_path": db_path, "output_dir": output_dir}
    db_manager.close()


@pytest.fixture
def event_recorder(monkeypatch):
    """Capture SSE publications for assertions."""
    captured = []

    original_publish = job_stream.publish

    async def _capture(update):
        captured.append(update)
        await original_publish(update)

    monkeypatch.setattr(job_stream, "publish", _capture)
    return captured


@pytest_asyncio.fixture
async def running_job_runner():
    """Start the global JobRunner for the duration of a test."""
    await job_runner.start()
    yield job_runner
    await job_runner.stop(cancel_running=True)


@pytest.fixture
def stub_indicator():
    """Register a lightweight indicator used to drive lifecycle scenarios."""
    indicator_id = "jobs_test_indicator"

    @indicator(
        id=indicator_id,
        name="Jobs Test Indicator",
        description="Stub indicator for lifecycle verification",
        input_layers={},
        parameters={
            "behavior": ParameterSchema(type="string", default="success"),
            "delay_seconds": ParameterSchema(type="number", default=0),
        },
        output_type=DataType.VECTOR,
        output_format="json",
    )
    async def _indicator_impl(
        layers: Dict[str, object],
        behavior: str = "success",
        delay_seconds: float = 0,
    ):
        if delay_seconds:
            await asyncio.sleep(delay_seconds)

        if behavior == "fail":
            raise RuntimeError("intentional failure")

        return {"behavior": behavior, "delay": delay_seconds}

    try:
        yield indicator_id
    finally:
        registry.unregister_indicator(indicator_id)
