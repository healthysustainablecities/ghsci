"""Tier 5 — what ``create_app_from_deployment`` refuses and closes.

Startup guards that were stranded inside the retired apply suite. None
has anything to do with the run API; they are about the production factory
itself, which is why they kept passing throughout the migration and only went
dark because the module carried a blanket skip.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest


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
