"""Tier 5 — the API's start binds every TOTP secret to its user (plan SEC-8).

The unit tier covers the sealing; this covers the wiring: a credential sealed
before binding, sitting in the store when the API starts, is re-sealed by the
lifespan before the first request, and its owner's codes still verify. Built
through ``create_app_from_deployment``, the production factory: the lifespan
the sweep runs in exists only there (``create_app``, which the documentation
app uses, has none).
"""

from __future__ import annotations

import base64
import secrets
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pyotp
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from ghsci.api.app import create_app_from_deployment
from ghsci.api.docs_app import _DOCS_TOTP_RING
from ghsci.auth.activation import SENTINEL_CONTENT
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import META_ACTIVATION
from ghsci.storage.sqlite.auth_store import AuthStore, default_auth_db_path
from tests._support.admin_app import deployment_for

pytestmark = pytest.mark.e2e


def test_the_api_start_binds_a_secret_sealed_before_binding(tmp_path: Path) -> None:
    deployment = deployment_for(tmp_path)
    Path(deployment.auth.sentinel_path).write_text(SENTINEL_CONTENT)
    for path in (deployment.storage.data_dir, deployment.storage.uploads_dir):
        assert path is not None
        Path(path).mkdir(parents=True, exist_ok=True)

    # What the service wrote before binding: nonce + AES-GCM, no associated data.
    version, _, encoded = _DOCS_TOTP_RING.split(",")[0].partition(":")
    key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    secret = pyotp.random_base32()
    nonce = secrets.token_bytes(12)
    legacy = nonce + AESGCM(key).encrypt(nonce, secret.encode("ascii"), None)
    now = datetime.now(UTC)
    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            repo.set_meta(META_ACTIVATION, "1", at=now)
            uid = repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email="boss@x.it",
                email_normalized="boss@x.it",
                email_verified=True,
                display_name=None,
                password_hash="h",
                role="admin",
                created_at=now,
            ).id
            repo.upsert_totp_credential(
                user_id=uid,
                secret_ciphertext=legacy,
                key_version=version,
                created_at=now,
            )
            repo.confirm_totp(uid, now)
    finally:
        store.close()

    app = create_app_from_deployment(deployment)
    with TestClient(app):  # the lifespan runs here
        runtime = app.state.auth_runtime
        with runtime.store.repository() as repo:
            credential = repo.get_totp_credential(uid)
            assert credential is not None
            assert credential.secret_ciphertext != legacy
            assert credential.confirmed_at is not None
            assert runtime.totp.verify_code(
                repo, uid, pyotp.TOTP(secret).now(), now=datetime.now(UTC)
            )
