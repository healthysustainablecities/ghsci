"""The worker subprocess honours ``storage.backend``.

The worker hardcoded the DuckDB standalone open for as long as only DuckDB
existed — correct right up until the Postgres edition became selectable, at
which point every run still computed into a project file the API no longer
read, and the launcher's file claim turned relaunches into ``ProjectDbBusy``
against a database nothing was going to open. These tests pin the two seams
that fix demanded: the worker's backend resolution and the launcher's claim.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.launch.run_launcher import _project_handoff
from ghsci.orchestration.worker import _open_project_backend_for
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import ProjectId
from tests._support.backends import POSTGRES_DSN_ENV

pytestmark = pytest.mark.integration


def _duckdb_deployment(tmp_path: Any) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


def _postgres_deployment(tmp_path: Any, dsn: str, schema: str) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "edition": "server",
            "storage": {
                "backend": "postgres",
                "dsn": dsn,
                "schema_name": schema,
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
            },
        }
    )


def test_worker_opens_duckdb_standalone_on_the_duckdb_backend(tmp_path: Any) -> None:
    deployment = _duckdb_deployment(tmp_path)
    project_id = ProjectId(uuid4())

    backend = _open_project_backend_for(deployment, project_id)
    try:
        assert type(backend).__name__ == "DuckdbProjectBackend"
    finally:
        backend.close()


def test_worker_resolves_postgres_through_the_registry(tmp_path: Any) -> None:
    """The exact path the subprocess takes: overlay loaded, backend selected by
    name, project handle opened — no app, no DuckDB file anywhere."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_wrk_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    deployment = _postgres_deployment(tmp_path, dsn, schema)
    project_id = ProjectId(uuid4())

    backend = _open_project_backend_for(deployment, project_id)
    try:
        assert "Postgres" in type(backend).__name__
        # A port the run path leans on immediately: the catalog sync target.
        assert backend.feature.list_current_features(feature_type_slug="region") == []
        # The DuckDB project file must NOT have appeared as a side effect.
        assert not (tmp_path / "projects").exists()
    finally:
        backend.close()
        import psycopg

        with psycopg.connect(dsn, autocommit=True) as admin:
            for suffix in ("_serving", "_curated", "_catalog", ""):
                admin.execute(f'DROP SCHEMA IF EXISTS "{schema}{suffix}" CASCADE')


def test_launcher_takes_no_file_claim_on_postgres(tmp_path: Any) -> None:
    """No file, no claim: the ``ProjectDbBusy`` relaunch failure came from
    claiming the unused DuckDB path on a Postgres deployment."""
    deployment = _postgres_deployment(
        tmp_path, "postgresql://unused@127.0.0.1:1/none", "ghsci_never"
    )
    context = SimpleNamespace(deployment=deployment)

    assert _project_handoff(context, ProjectId(uuid4())) is None


def test_launcher_still_claims_the_file_on_duckdb(tmp_path: Any) -> None:
    deployment = _duckdb_deployment(tmp_path)
    project_id = ProjectId(uuid4())
    context = SimpleNamespace(deployment=deployment)

    handoff = _project_handoff(context, project_id)
    assert handoff is not None
    handoff.release()
