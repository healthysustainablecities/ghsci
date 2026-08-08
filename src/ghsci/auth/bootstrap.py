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
            if repo.count_active_admins() > 0:
                print("an admin already exists; nothing to do")
                return 0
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
                "  (auth.public_base_url is unset — prefix the path with the "
                "deployment's origin)"
            )
        if args.adopt_unowned:
            print(
                "--adopt-unowned: recorded intent; the backfill runs in the "
                "cutover sequence AFTER this administrator has accepted the "
                "invite and confirmed TOTP (phase 2 wiring)."
            )
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
