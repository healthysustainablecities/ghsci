"""Tier 5 — what ``create_app_from_deployment`` refuses and forwards.

Two startup guards that were stranded inside the retired apply suite. Neither
has anything to do with the run API; they are about the production factory
itself, which is why they kept passing throughout the migration and only went
dark because the module carried a blanket skip.
"""

from __future__ import annotations

import base64
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.testing import make_project_config


@pytest.mark.e2e
def test_production_lifespan_closes_the_owned_oauth_client(tmp_path: Path) -> None:
    """The factory-created httpx pool must not survive application shutdown."""

    from fastapi.testclient import TestClient

    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
            },
            "cache": {"dir": str(tmp_path / "cache")},
            "auth": {
                "mode": "bootstrap",
                "secret_key": "s" * 32,
                "totp_encryption_keys": "v1:"
                + base64.urlsafe_b64encode(b"t" * 32).decode(),
                "public_base_url": "https://app.example",
                "cookie_name": "__Host-ghsci_session",
                "google_client_id": "client-id",
                "google_client_secret": "client-secret",
            },
        }
    )
    app = create_app_from_deployment(deployment)
    oauth = app.state.auth_runtime.oauth
    assert oauth is not None
    owned_client = oauth._client  # noqa: SLF001 - lifecycle contract under test

    with TestClient(app):
        assert not owned_client.is_closed

    assert owned_client.is_closed


@pytest.mark.e2e
def test_create_app_from_deployment_honors_reconcile_at_startup_setting(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #6): the production factory must
    forward ``DeploymentConfig.executor.reconcile_orphaned_at_startup``
    to ``create_app``. Without this, multi-worker deployments couldn't
    disable the destructive startup reconciliation pass.

    Drive: seed a backend with an active run, then construct an app
    via ``create_app_from_deployment`` with the setting turned OFF.
    The active run must NOT be reconciled."""
    from datetime import UTC
    from datetime import datetime as _dt

    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.duckdb import DuckdbBackend
    from ghsci.storage.ids import ProjectId

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                # Production parity: when uploads_dir is unset the
                # runtime would refuse to start. We don't need
                # the sandbox here (this test seeds runs
                # directly), so opt into unrestricted dev mode
                # explicitly.
                "allow_unrestricted_uploads": True,
            },
            "executor": {"reconcile_orphaned_at_startup": False},
        }
    )

    # Seed a "live" run via a separate backend handle (simulating
    # another worker's in-flight write) and close it BEFORE creating
    # the app — DuckDB is single-writer, so we can't hold both
    # simultaneously, but the run row persists across handles.
    seed_backend = DuckdbBackend(deployment)
    try:
        cfg = make_project_config()
        pid = ProjectId(uuid4())
        seed_backend.project_config.save_intent(pid, cfg)
        snap = seed_backend.project_config.create_snapshot(
            pid, cfg, source="api", code_version="t"
        )
        live = seed_backend.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            intent_json={},
            scenario_id=None,
            created_by="t",
            code_version="t",
        )
        seed_backend.run.mark_run_running(live.id, started_at=_dt.now(UTC))
    finally:
        seed_backend.close()

    # Now construct the app — reconciliation should NOT fire because
    # the deployment setting is False. The live run stays running.
    app = create_app_from_deployment(deployment)
    try:
        after = app.state.backend.run.get(live.id)
        assert after.status == "running"
        assert after.error is None
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_create_app_from_deployment_refuses_default_uploads(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #15): default deployment with
    no ``uploads_dir`` and no explicit
    ``allow_unrestricted_uploads`` opt-in must FAIL at startup,
    not silently expose unsandboxed source paths."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                # uploads_dir intentionally unset, allow flag default False
            },
        }
    )
    with pytest.raises(ValueError, match="uploads_dir is required"):
        create_app_from_deployment(deployment)
