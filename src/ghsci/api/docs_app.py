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
  env;
- **no database until something reads one.** The schema and the routing
  table touch no storage, so the contract builds on a machine that cannot
  open DuckDB at all (no spatial extension, and no network to fetch it).

``make dump-openapi`` calls :func:`build_documentation_app`; committing its
output is what keeps ``schema.d.ts`` and Swagger honest about
authentication (§2.6).
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI
from pydantic import SecretStr

from ghsci.settings.deployment import AuthSettings, DeploymentConfig
from ghsci.storage.sqlite.auth_store import AuthStore

if TYPE_CHECKING:
    from ghsci.storage.duckdb import DuckdbBackend
    from ghsci.storage.interfaces.backend import GlobalBackend

#: Deterministic, clearly-non-production material. 32+ bytes to satisfy the
#: constructors; never used to protect anything.
_DOCS_SECRET = "documentation-app-secret-key-not-for-production-0000"  # noqa: S105
_DOCS_TOTP_RING = "v1:ZG9jcy1vbmx5LXRvdHAta2V5LTMyLWJ5dGVzLSMjIyM="


def documentation_auth_settings(sentinel_path: Path) -> AuthSettings:
    """The canonical ``enforced`` settings over a throwaway sentinel."""

    return AuthSettings(
        mode="enforced",
        secret_key=SecretStr(_DOCS_SECRET),
        totp_encryption_keys=SecretStr(_DOCS_TOTP_RING),
        sentinel_path=sentinel_path,
        cookie_secure=False,
    )


class _StorageOnFirstUse:
    """The DuckDB backend, opened by the first attribute read.

    A test that serves this app gets the real backend the moment a route, or
    the test itself through ``app.state.backend``, touches it. Opening is
    serialized: the first requests can arrive together on the DB gate's
    worker threads, and two opens of one file would leak the loser's lock.
    """

    def __init__(self, deployment: DeploymentConfig) -> None:
        self._deployment = deployment
        self._backend: DuckdbBackend | None = None
        self._lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        with self._lock:
            if self._backend is None:
                from ghsci.storage.duckdb import DuckdbBackend

                self._backend = DuckdbBackend(self._deployment)
        return getattr(self._backend, name)

    def close_if_opened(self) -> None:
        # A method, so ``__getattr__`` (which opens) never sees the name.
        with self._lock:
            if self._backend is not None:
                self._backend.close()
                self._backend = None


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
    from ghsci.storage.sqlite.backend import SqliteControlPlane

    plane = SqliteControlPlane(root / "control.sqlite")
    auth_store = AuthStore(root / "auth.sqlite")
    storage = _StorageOnFirstUse(deployment)
    app = create_app(
        cast("GlobalBackend", storage),
        control_plane=plane,
        auth=documentation_auth_settings(sentinel),
        auth_store=auth_store,
    )
    # Most callers only read the schema and never run a lifespan, so everything
    # closes with the app, and a temp dir made here goes with it.
    weakref.finalize(
        app, _release, storage, plane, auth_store, root if scratch_dir is None else None
    )
    return app


def _release(
    storage: _StorageOnFirstUse,
    plane: Any,
    auth_store: AuthStore,
    made_dir: Path | None,
) -> None:
    storage.close_if_opened()
    plane.close()
    auth_store.close()
    if made_dir is not None:
        shutil.rmtree(made_dir, ignore_errors=True)
