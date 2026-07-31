"""``server.serve_frontend`` turns a missing SPA into a startup failure.

``server.frontend_dir`` is optional so tests and API-only deployments can skip
it. That makes a dropped environment variable indistinguishable from a healthy
API: ``/api/v1/health`` passes either way and the UI is simply gone. Production
sets ``serve_frontend=true`` so the composition root refuses to boot instead.

The check runs before ``StorageManager`` is constructed, so these never touch a
database.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.api import create_app_from_deployment
from ghsci.settings.deployment import DeploymentConfig


def _deployment(**server: object) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {"allow_unrestricted_uploads": True},
            "server": server,
        }
    )


@pytest.mark.unit
def test_serve_frontend_without_a_directory_fails_fast() -> None:
    with pytest.raises(ValueError, match="serve_frontend is True"):
        create_app_from_deployment(_deployment(serve_frontend=True))


@pytest.mark.unit
def test_serve_frontend_without_an_index_html_fails_fast(tmp_path: Path) -> None:
    """An empty or wrong directory is the likelier operator error: the variable
    is set, but points at a path the build never wrote."""
    with pytest.raises(ValueError, match="no.*index.html"):
        create_app_from_deployment(
            _deployment(serve_frontend=True, frontend_dir=tmp_path)
        )


@pytest.mark.unit
def test_index_html_must_be_a_file_not_a_directory(tmp_path: Path) -> None:
    (tmp_path / "index.html").mkdir()
    with pytest.raises(ValueError, match="no.*index.html"):
        create_app_from_deployment(
            _deployment(serve_frontend=True, frontend_dir=tmp_path)
        )


@pytest.mark.unit
def test_frontend_dir_alone_does_not_require_the_assertion(tmp_path: Path) -> None:
    """``serve_frontend`` defaults False, so an unset assertion must not start
    rejecting configurations that were previously valid."""
    deployment = _deployment(frontend_dir=tmp_path)
    assert deployment.server.serve_frontend is False
    assert deployment.server.frontend_dir == tmp_path


@pytest.mark.unit
def test_settings_default_to_no_frontend() -> None:
    server = _deployment().server
    assert server.frontend_dir is None
    assert server.serve_frontend is False
