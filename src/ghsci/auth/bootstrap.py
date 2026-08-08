"""``python -m ghsci.auth.bootstrap`` — the first administrator (§4.5).

Runs on the box against the configured deployment, opening ``auth.sqlite``
**directly** — not through the running API, so no privileged endpoint exists
to attack. Idempotent: if any admin exists it prints so and exits 0, safe in
a deploy script.

The admin is created with **no password** and a one-time invite URL is
printed — the operator opens it and chooses a password (then enrolls TOTP,
§4.9) through the same flow everyone else gets. No password on a command
line, nothing in shell history, no default credential.

``--adopt-unowned`` (assign every ``owner_id IS NULL`` project to the
admin) parses now and executes in phase 2 — during the cutover it runs
*after* the administrator has accepted and confirmed TOTP, so projects
adopt a real, confirmed identity.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import UTC, datetime, timedelta

from ghsci.auth.passwords import hash_token, new_token
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import AuthInviteId
from ghsci.storage.sqlite.auth_store import AuthStore, default_auth_db_path


def _invite_url(deployment: DeploymentConfig, raw_token: str) -> str:
    """Fragment form (§4.5): the token never reaches any server log."""

    base = deployment.auth.public_base_url
    prefix = str(base).rstrip("/") if base is not None else ""
    return f"{prefix}/invite#token={raw_token}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.auth.bootstrap",
        description="Create the first administrator invite (idempotent).",
    )
    parser.add_argument("--email", required=True, help="administrator address")
    parser.add_argument(
        "--adopt-unowned",
        action="store_true",
        help=(
            "assign every unowned project to this administrator "
            "(runs after the admin has accepted and confirmed TOTP)"
        ),
    )
    args = parser.parse_args(argv)

    deployment = DeploymentConfig()
    store = AuthStore(default_auth_db_path(deployment))
    try:
        now = datetime.now(UTC)
        email = args.email.strip().lower()
        with store.repository() as repo:
            admin_exists = repo.count_active_admins() > 0
            owner = repo.get_user_by_email(email)
            if not admin_exists:
                raw = new_token()
                repo.create_invite(
                    invite_id=AuthInviteId(uuid.uuid4()),
                    email_normalized=email,
                    token_hash=hash_token(raw),
                    role="admin",
                    purpose="invite",
                    invited_by=None,
                    created_at=now,
                    expires_at=now + timedelta(seconds=deployment.auth.invite_ttl_s),
                )
                print("first-admin invite created; open this URL once:")
                print(f"  {_invite_url(deployment, raw)}")
                if deployment.auth.public_base_url is None:
                    print(
                        "  (auth.public_base_url is unset — prefix the path with "
                        "the deployment's origin)"
                    )
                if args.adopt_unowned:
                    print(
                        "--adopt-unowned deferred: no confirmed administrator "
                        "exists yet. Re-run with --adopt-unowned AFTER the invite "
                        "is accepted and TOTP confirmed, so projects adopt a real "
                        "identity."
                    )
                return 0
        print("an admin already exists; no invite created")
        if not args.adopt_unowned:
            return 0
        if owner is None or owner.role != "admin" or owner.status != "active":
            print(
                f"--adopt-unowned: no active administrator with address {email!r};"
                " nothing adopted"
            )
            return 1
        return _adopt_unowned(deployment, str(owner.id))
    finally:
        store.close()


def _adopt_unowned(deployment: DeploymentConfig, owner_id: str) -> int:
    """Assign every unowned project to ``owner_id`` (§7.1). Opens the DuckDB
    global tier directly, so it must not run while the API holds it — run it
    inside the cutover maintenance window with the API stopped."""

    from ghsci.storage.manager import StorageManager

    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        count = backend.project_config.adopt_unowned_projects(owner_id)
        # Keep the lazy SQLite mirror in step where mirror rows exist.
        manager.open_control_plane().project_config.adopt_unowned_projects(owner_id)
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()
    print(f"adopted {count} unowned project(s) to administrator {owner_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
