"""Startup invariants of a production deployment, checked before anything opens.

Each is a startup failure rather than a silent downgrade: a configuration that
would serve in a weaker mode than the operator believes stops the process with
the instruction that fixes it. ``create_app`` deliberately trusts its inputs so
tests can compose freely; the production composition root
(``create_app_from_deployment``) runs these first.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from ghsci.auth.activation import check_startup_invariants
from ghsci.auth.deployment_security import validate_auth_deployment
from ghsci.settings.deployment import DeploymentConfig


def reject_names_that_set_nothing(names: Iterable[str]) -> None:
    """``pydantic-settings`` nests ``GHSCI_<x>__<y>`` only when ``<x>`` is a
    section, so ``GHSCI_STORGE__DATA_DIR`` and ``GHSCI_AUTH_MODE`` never reach
    ``DeploymentConfig``: no error, and the default stays in force. Here and not
    on the model, whose code is part of every loader's identity."""
    sections = DeploymentConfig.model_fields
    for name in names:
        if not name.upper().startswith("GHSCI_"):
            continue
        rest = name[len("GHSCI_") :].lower()
        section, nested, _ = rest.partition("__")
        if nested:
            if section not in sections:
                raise ValueError(
                    f"{name} sets nothing: {section!r} is not a settings section"
                )
            continue
        for known, field in sections.items():
            fields = getattr(field.annotation, "model_fields", {})
            if rest.startswith(f"{known}_") and rest[len(known) + 1 :] in fields:
                raise ValueError(
                    f"{name} sets nothing: a section and its field are "
                    f"joined by two underscores (GHSCI_{known.upper()}__...)"
                )


_log = logging.getLogger("ghsci.api.startup")


def warn_if_row_security_is_inert(deployment: DeploymentConfig) -> None:
    """Say so, at error level, when PostgreSQL row security is not in force.

    The policies are enabled but not forced, so the login that owns the tables
    is exempt from them: projects are then kept apart by the application's own
    checks alone. Not a refusal: ``owner`` is the default role, and a refusal
    would stop every such deployment at its next upgrade.
    """
    storage = deployment.storage
    if (
        storage.backend == "duckdb"
        or deployment.auth.mode == "disabled"
        or storage.runtime_role != "owner"
        or storage.app_dsn is not None  # requests use the restricted login
    ):
        return
    _log.error(
        "PostgreSQL row security is not in force: GHSCI_STORAGE__RUNTIME_ROLE "
        "is 'owner', and the login that owns the tables is exempt from the "
        "row security policies. With sign-in on, members' projects are kept "
        "apart only by the application's own checks. Set it to 'application' "
        "with a restricted login: docs/architecture/POSTGRES_RUNTIME_ROLES.md."
    )


def validate_deployment(deployment: DeploymentConfig) -> None:
    """Raise ``ValueError`` naming the fix for any unsafe or incomplete setting."""

    # Production safety: require ``uploads_dir`` unless the operator
    # has explicitly opted into unrestricted source paths
    # (``allow_unrestricted_uploads=True``). Codex M6 review #15
    # caught the prior default — None ``uploads_dir`` silently
    # disabled the path sandbox at runtime, so a default-config
    # deployment was a server-side file read + DoS surface.
    if (
        deployment.storage.uploads_dir is None
        and not deployment.storage.allow_unrestricted_uploads
    ):
        raise ValueError(
            "DeploymentConfig.storage.uploads_dir is required for "
            "production API deployments. Set it to the operator-"
            "controlled directory under which client source paths "
            "must resolve, OR set "
            "DeploymentConfig.storage.allow_unrestricted_uploads=True "
            "to explicitly opt in to unsandboxed paths (dev only)."
        )
    # Production safety: ``frontend_dir`` is optional so tests and API-only
    # deployments can skip it, but that makes a dropped environment variable
    # indistinguishable from a healthy API — /health passes either way and the
    # UI is simply gone. ``serve_frontend`` turns that into a startup failure.
    frontend_dir = deployment.server.frontend_dir
    if deployment.server.serve_frontend:
        if frontend_dir is None:
            raise ValueError(
                "DeploymentConfig.server.serve_frontend is True but "
                "server.frontend_dir is unset. Point it at the built SPA "
                "(adapter-static output), or set serve_frontend=False for an "
                "API-only deployment."
            )
        if not (frontend_dir / "index.html").is_file():
            raise ValueError(
                f"DeploymentConfig.server.frontend_dir ({frontend_dir}) has no "
                "readable index.html. Expected the adapter-static build output; "
                "run `npm run build` in svelte/ or correct the path."
            )
    # ---- Multi-user auth startup invariants (21_MULTI_USER.md §4.0) -----
    #
    # The symmetric sentinel check runs in EVERY mode — `disabled` after the
    # cutover must refuse just as `enforced` before it does — and the
    # cross-field requirements (secret ≥32 bytes, TOTP key ring) are
    # startup failures, not silent downgrades.
    auth_settings = deployment.auth
    warn_if_row_security_is_inert(deployment)
    check_startup_invariants(auth_settings)
    validate_auth_deployment(auth_settings, deployment.mail)
    if auth_settings.mode != "disabled":
        if (
            auth_settings.secret_key is None
            or len(auth_settings.secret_key.get_secret_value().encode("utf-8")) < 32
        ):
            raise ValueError(
                "GHSCI_AUTH__SECRET_KEY must be set (>=32 bytes) whenever "
                "GHSCI_AUTH__MODE is not 'disabled'. Generate one with: "
                'python -c "import secrets;print(secrets.token_urlsafe(48))"'
            )
        if auth_settings.totp_encryption_keys is None:
            raise ValueError(
                "GHSCI_AUTH__TOTP_ENCRYPTION_KEYS must be set whenever "
                "GHSCI_AUTH__MODE is not 'disabled' (format: "
                "'v1:<urlsafe-b64 32-byte key>[,older...]'). Generate one "
                'with: python -c "import base64,secrets;'
                "print('v1:'+base64.urlsafe_b64encode(secrets.token_bytes(32))"
                '.decode())"'
            )
