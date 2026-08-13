"""Tier 4 — §5.2: identity survives every reset, by construction.

``data/auth.sqlite`` and the activation sentinel must never appear in any
reset manifest. This is the regression net that stops someone helpfully
adding identity to ``ResetTarget`` later — the property the whole
separate-file design (§3 D1) exists to guarantee.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghsci.api.maintenance_service import build_reset_manifest
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import AuthUserId
from tests._support.identity import auth_store

pytestmark = pytest.mark.integration


def _deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
            }
        }
    )


@pytest.mark.parametrize("operation", ["factory_reset", "offline_reset"])
def test_auth_db_and_sentinel_are_never_reset_targets(
    tmp_path: Path, operation: str
) -> None:
    deployment = _deployment(tmp_path)
    targets = build_reset_manifest(deployment, operation=operation)  # type: ignore[arg-type]

    paths = {str(t.path) for t in targets}
    auth_db = str(deployment.storage.auth_db_path)
    sentinel = str(deployment.auth.sentinel_path)

    assert auth_db not in paths, (
        f"auth.sqlite ({auth_db}) is a {operation} target — identity must "
        "survive every reset by construction (§5.2)"
    )
    assert sentinel not in paths
    # Belt-and-braces: no target path is even inside the auth file's name.
    assert not any("auth.sqlite" in p for p in paths)


def test_identity_survives_a_simulated_offline_reset(tmp_path: Path) -> None:
    """The offline reset removes global.sqlite + the data tree; a separate
    auth.sqlite beside it is untouched and its user still authenticates."""

    deployment = _deployment(tmp_path)
    with auth_store(tmp_path) as store:
        with store.repository() as repo:
            user = repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email="survivor@x.it",
                email_normalized="survivor@x.it",
                email_verified=True,
                display_name=None,
                password_hash="hash",
                role="admin",
                created_at=datetime.now(UTC),
            )

        # Simulate the offline reset: remove every manifest target file/dir.
        targets = build_reset_manifest(deployment, operation="offline_reset")
        for target in targets:
            path = target.path
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                for child in path.iterdir():
                    if child.is_file():
                        child.unlink()

        # The identity store file is still present and the user still resolves.
        assert Path(deployment.storage.auth_db_path).exists()
        with store.repository() as repo:
            still = repo.get_user_by_email("survivor@x.it")
            assert still is not None and still.id == user.id
