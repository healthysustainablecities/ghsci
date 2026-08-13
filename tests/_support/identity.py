"""Identity-store support — context managers, no fixtures (house rule).

``auth_store`` yields a pool over a temp ``auth.sqlite``; ``seeded_admin`` /
``seeded_member`` insert users directly through the repository (tests that
exercise the HTTP flow instead go through ``tests/_support/auth_http.py``).
Deliberately independent of ``control_plane(...)`` — the identity tier's
whole point is that split (21_MULTI_USER.md §3 D1).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ghsci.auth.passwords import hash_token
from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import AuthUser
from ghsci.storage.sqlite.auth_store import AuthStore


@contextmanager
def auth_store(tmp_path: Path | Any) -> Iterator[AuthStore]:
    store = AuthStore(Path(tmp_path) / "auth.sqlite")
    try:
        yield store
    finally:
        store.close()


def seed_user(
    store: AuthStore,
    *,
    email: str,
    role: str = "member",
    password_hash: str | None = "seeded-hash",
) -> AuthUser:
    now = datetime.now(UTC)
    with store.repository() as repo:
        return repo.create_user(
            user_id=AuthUserId(uuid.uuid4()),
            email=email,
            email_normalized=email.strip().lower(),
            email_verified=True,
            display_name=None,
            password_hash=password_hash,
            role=role,  # type: ignore[arg-type]
            created_at=now,
        )


def seed_invite(
    store: AuthStore,
    *,
    email: str,
    raw_token: str,
    role: str = "member",
    purpose: str = "invite",
    ttl: timedelta = timedelta(days=7),
) -> None:
    now = datetime.now(UTC)
    with store.repository() as repo:
        repo.create_invite(
            invite_id=AuthInviteId(uuid.uuid4()),
            email_normalized=email.strip().lower(),
            token_hash=hash_token(raw_token),
            role=role,  # type: ignore[arg-type]
            purpose=purpose,  # type: ignore[arg-type]
            invited_by=None,
            created_at=now,
            expires_at=now + ttl,
        )
