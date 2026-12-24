"""An admin-authenticated client over a DEPLOYMENT-backed app.

The admin e2e tests build their client from ``build_documentation_app``, which
calls ``create_app``. That wires neither ``app.state.control_plane`` nor
``app.state.deployment`` — those exist only in ``create_app_from_deployment`` —
so anything reading workflow activity, the storage cache or the deployment
config is unexercisable there.

Standing this up is more than swapping the factory. ``create_app_from_deployment``
also runs ``check_startup_invariants`` and ``check_store_marker``, which
``create_app`` skips, so in ``enforced`` mode the sentinel must exist and the
activation marker must already be mirrored into the identity store. Both are
done here, once, rather than in every test that needs a real deployment.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.app import create_app_from_deployment
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.auth.activation import SENTINEL_CONTENT
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.interfaces.identity import META_ACTIVATION
from ghsci.storage.sqlite.auth_store import AuthStore, default_auth_db_path
from tests._support.auth_http import accept_invite, enroll_and_verify_totp


def deployment_for(tmp_path: Path) -> DeploymentConfig:
    """Everything under ``tmp_path``. The sentinel path especially: its default
    is ``/opt/ghsci/.auth-enforced``, which a test must never touch."""

    sentinel = tmp_path / ".auth-enforced"
    auth = documentation_auth_settings(sentinel)
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path / "data"),
                "project_db_dir": str(tmp_path / "data" / "projects"),
                "global_db_path": str(tmp_path / "data" / "global.duckdb"),
                "uploads_dir": str(tmp_path / "data" / "uploads"),
            },
            "cache": {"dir": str(tmp_path / "cache")},
            # Into the test's own tmp dir: the default is relative to the working
            # directory, so leaving it would append run lineage into ./logs.
            "lineage": {"transport": "file", "file_path": str(tmp_path / "lineage")},
            # Python-mode dump, NOT mode="json": the auth secrets are
            # ``SecretStr`` and a JSON dump masks them to ``**********``,
            # which fails the >=32-byte startup check.
            "auth": auth.model_dump(),
        }
    )


@contextmanager
def admin_deployment_client(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """A signed-in administrator on an app with a real control plane.

    Entered as a context manager so the LIFESPAN runs: the storage sweep's
    background task and its request event only exist inside it.
    """

    deployment = deployment_for(tmp_path)
    # `enforced` refuses to start without it. `documentation_auth_settings`
    # supplies the PATH; `build_documentation_app` is what writes the file, and
    # this fixture does not use that factory.
    Path(deployment.auth.sentinel_path).write_text(SENTINEL_CONTENT)
    for path in (
        deployment.storage.data_dir,
        deployment.storage.project_db_dir,
        deployment.storage.uploads_dir,
    ):
        if path is not None:
            Path(path).mkdir(parents=True, exist_ok=True)

    # `bootstrap_main` re-derives its OWN DeploymentConfig through the CLI
    # loader, so it reads the environment rather than the object above. Without
    # these it would provision the administrator into a different database than
    # the app serves.
    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(deployment.storage.data_dir))
    monkeypatch.setenv("GHSCI_AUTH__MODE", "enforced")
    monkeypatch.setenv("GHSCI_AUTH__SENTINEL_PATH", str(deployment.auth.sentinel_path))
    monkeypatch.setenv(
        "GHSCI_AUTH__SECRET_KEY",
        deployment.auth.secret_key.get_secret_value()
        if deployment.auth.secret_key
        else "",
    )
    monkeypatch.setenv(
        "GHSCI_AUTH__TOTP_ENCRYPTION_KEYS",
        deployment.auth.totp_encryption_keys.get_secret_value()
        if deployment.auth.totp_encryption_keys
        else "",
    )

    # `enforced` refuses to start against a store that was never activated —
    # the guard that stops a half-migrated deployment issuing sessions. The
    # activation command mirrors this marker; a test seeds it directly.
    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            repo.set_meta(META_ACTIVATION, "1", at=datetime.now(UTC))
    finally:
        store.close()

    with TestClient(create_app_from_deployment(deployment)) as client:
        assert bootstrap_main(["--email", "admin@example.org"]) == 0
        match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
        assert match, "bootstrap printed no invite URL"
        accept_invite(client, match.group(1))
        enroll_and_verify_totp(client)
        yield client
