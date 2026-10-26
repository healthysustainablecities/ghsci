"""The canonical documentation app (21_MULTI_USER.md §4.0).

Conditional mounting means a default (``disabled``) app emits a schema with
no auth routes, and a real ``enforced`` app demands the sentinel, secrets, a
key ring and an identity store. The published contract must be the complete
``enforced`` surface, independent of the developer's environment — so this
factory builds exactly that, hermetically:

- a temporary sentinel and a temporary identity database, both discarded;
- deterministic non-production secrets (fixed strings — the schema carries
  no secret material, but determinism keeps ``openapi.json`` reproducible);
- no persistent writes, and **no reads of production environment
  credentials** — the config is constructed programmatically, never from
  env.

``make dump-openapi`` calls :func:`build_documentation_app`; committing its
output is what keeps ``schema.d.ts`` and Swagger honest about
authentication (§2.6).
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import FastAPI
from pydantic import SecretStr

from ghsci.settings.deployment import AuthSettings, DeploymentConfig
from ghsci.storage.sqlite.auth_store import AuthStore

#: Deterministic, clearly-non-production material. 32+ bytes to satisfy the
#: constructors; never used to protect anything.
_DOCS_SECRET = "documentation-app-secret-key-not-for-production-0000"  # noqa: S105
_DOCS_TOTP_RING = "v1:ZG9jcy1vbmx5LXRvdHAta2V5LTMyLWJ5dGVzLSMjIyM="


def documentation_auth_settings(sentinel_path: Path) -> AuthSettings:
    """The canonical ``enforced`` settings over a throwaway sentinel."""

    return AuthSettings(
        mode="enforced",
        secret_key=SecretStr(_DOCS_SECRET),
        totp_encryption_keys=_DOCS_TOTP_RING,
        sentinel_path=sentinel_path,
        cookie_secure=False,
    )


def build_documentation_app(scratch_dir: Path | None = None) -> FastAPI:
    """The full route surface for schema generation. Everything lives under
    ``scratch_dir`` (a fresh temp dir when ``None``) and is never touched
    again — the app is built for ``.openapi()``, not for serving."""

    root = Path(scratch_dir) if scratch_dir is not None else Path(tempfile.mkdtemp())
    sentinel = root / ".auth-enforced"
    sentinel.write_text("ghsci-auth-enforced\n")

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(root),
                "global_db_path": str(root / "g.duckdb"),
                "project_db_dir": str(root / "p"),
            }
        }
    )
    from ghsci.api.app import create_app
    from ghsci.storage.duckdb import DuckdbBackend

    return create_app(
        DuckdbBackend(deployment),
        auth=documentation_auth_settings(sentinel),
        auth_store=AuthStore(root / "auth.sqlite"),
    )
