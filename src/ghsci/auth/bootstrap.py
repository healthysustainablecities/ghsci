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
admin, except the built-in example fixture, which stays unowned by design)
parses now and executes in phase 2 — during the cutover it runs *after* the
administrator has accepted and confirmed TOTP, so projects adopt a real,
confirmed identity.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, timedelta

from pydantic import EmailStr, TypeAdapter, ValidationError

from ghsci.auth.emails import normalize_email
from ghsci.auth.env import add_env_file_argument, load_cli_context
from ghsci.auth.mail import invite_url
from ghsci.auth.passwords import hash_token, new_token
from ghsci.settings import DeploymentConfig
from ghsci.settings.examples import BUILTIN_EXAMPLE_CODENAMES
from ghsci.storage.ids import AuthInviteId, new_row_id
from ghsci.storage.sqlite.auth_store import AuthStore, default_auth_db_path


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
            "assign every unowned project except the built-in example to "
            "this administrator (runs after the admin has accepted and "
            "confirmed TOTP)"
        ),
    )
    add_env_file_argument(parser)
    args = parser.parse_args(argv)
    # The same rule the sign-in form applies (`LoginRequest.email`). An address
    # it refuses would get an invite, a password and an authenticator, and then
    # could never sign in: "Incorrect email or password", for good.
    try:
        TypeAdapter(EmailStr).validate_python(args.email.strip())
    except ValidationError as exc:
        parser.error(f"--email {args.email!r}: {exc.errors()[0]['msg']}")
    deployment = load_cli_context(args.env_file).deployment
    store = AuthStore(default_auth_db_path(deployment))
    try:
        now = datetime.now(UTC)
        email = normalize_email(args.email)
        with store.repository() as repo:
            admin_exists = repo.count_active_admins() > 0
            owner = repo.get_user_by_email(email)
            if not admin_exists:
                # Re-running before the first invite is accepted is the normal
                # case, not an error: the operator lost the terminal, or the
                # URL scrolled away. Only the token's HASH is stored, so a
                # pending invite whose URL nobody has is unusable — revoking it
                # costs nothing and is the only way to mint a replacement past
                # the one-live-invite-per-address index.
                for pending in repo.list_invites():
                    if (
                        pending.email_normalized == email
                        and pending.accepted_at is None
                        and pending.revoked_at is None
                    ):
                        repo.revoke_invite(pending.id, now)
                        print(
                            "revoked the previous unaccepted invite for this "
                            "address (its URL can no longer be recovered)"
                        )
                raw = new_token()
                repo.create_invite(
                    invite_id=AuthInviteId(new_row_id()),
                    email_normalized=email,
                    token_hash=hash_token(raw),
                    role="admin",
                    purpose="invite",
                    invited_by=None,
                    created_at=now,
                    expires_at=now + timedelta(seconds=deployment.auth.invite_ttl_s),
                )
                print("first-admin invite created; open this URL once:")
                print(f"  {invite_url(deployment.auth, raw)}")
                # The token rides in the FRAGMENT so it never reaches a server
                # log — which also means it is the part a terminal or chat
                # client is most likely to drop when it linkifies the line.
                # Say so, because a truncated link lands on the sign-in page
                # with no account, and looks like the invite failed.
                print(
                    "  (copy the WHOLE line including the #token=... part; "
                    "clicking a linkified version may drop it)"
                )
                if deployment.auth.public_base_url is None:
                    print(
                        "  (auth.public_base_url is unset — prefix the path with "
                        "the deployment's origin, and use exactly that origin in "
                        "the browser: the server refuses requests from any other)"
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
    """Assign every unowned project to ``owner_id`` (§7.1), except the built-in
    example fixtures (§6.4), in the control plane, then ensure each adopted
    project's anchor (spec D8). Opens the global tier directly, so it must not
    run while the API holds it — run it inside the cutover maintenance window
    with the API stopped."""

    from ghsci.storage.manager import StorageManager

    manager = StorageManager(deployment=deployment)
    backend = manager.open_maintenance_backend()
    try:
        projects = manager.open_control_plane().project_config
        count = projects.adopt_unowned_projects(
            owner_id, except_codenames=BUILTIN_EXAMPLE_CODENAMES
        )
        for record in projects.list_projects_for_owner(owner_id):
            backend.project_anchor.ensure(record)
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()
    print(
        f"adopted {count} unowned project(s) to administrator {owner_id}; "
        "the built-in example fixture stays unowned"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
