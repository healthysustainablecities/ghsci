"""Tier 4 — the backup/restore drill (§9.5).

A backup nobody has restored is a hypothesis. These run the real drill: take a
snapshot, damage the live store, restore it, and assert the three properties
that make a restore *safe* rather than merely successful —

1. both members come back (``global.sqlite`` too — it holds the upload mapping
   catalog, without which historical snapshots are unreadable or, worse,
   resolvable by the wrong person);
2. the session generation is bumped, so every cookie issued after the backup
   was taken stops working — those are precisely the sessions belonging to
   users who may have been disabled since;
3. an activated deployment restored from a pre-activation backup comes back
   activated, because the filesystem sentinel outranks the database.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghsci.auth.activation import SENTINEL_CONTENT
from ghsci.auth.backup import backup, restore
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import META_ACTIVATION, UserDeletionOperation
from ghsci.storage.sqlite.auth_store import AuthStore, default_auth_db_path
from ghsci.storage.sqlite.backend import SqliteControlPlane, default_control_db_path

pytestmark = pytest.mark.integration

NOW = datetime(2026, 8, 9, 10, 0, tzinfo=UTC)


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    data = tmp_path / "data"
    data.mkdir()
    return DeploymentConfig(
        storage={"data_dir": data},
        auth={
            "mode": "bootstrap",
            "secret_key": "x" * 48,
            "sentinel_path": tmp_path / "sentinel" / ".auth-enforced",
        },
    )


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    return tmp_path / "backups"


def _seed(deployment: DeploymentConfig, email: str) -> str:
    """One user in auth.sqlite, one project row in the control plane."""

    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            user = repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email=email,
                email_normalized=email,
                email_verified=True,
                display_name=None,
                password_hash="argon2-ish",
                role="member",
                created_at=NOW,
            )
    finally:
        store.close()
    plane = SqliteControlPlane(default_control_db_path(deployment))
    try:
        plane.project_config.save_draft(
            str(uuid.uuid4()),
            name="LP",
            codename="lp",
            config={},
            create_if_absent=True,
        )
    finally:
        plane.close()
    return str(user.id)


def _emails(deployment: DeploymentConfig) -> set[str]:
    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            return {u.email for u in repo.list_users()}
    finally:
        store.close()


def _generation(deployment: DeploymentConfig) -> int:
    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            return repo.current_generation()
    finally:
        store.close()


def _stamp(archive: Path) -> str:
    return sorted(p.name.rsplit(".", 1)[1] for p in archive.glob("auth.sqlite.*"))[-1]


def test_backup_covers_both_databases(
    deployment: DeploymentConfig, archive: Path
) -> None:
    _seed(deployment, "a@x.it")

    written = backup(deployment, directory=archive, keep=3, now=NOW)

    names = {p.name.split(".", 1)[0] for p in written}
    assert names == {"auth", "global"}, [p.name for p in written]


def test_the_archive_is_not_world_readable(
    deployment: DeploymentConfig, archive: Path
) -> None:
    """A backup contains every password hash and session fingerprint in the
    deployment; the web tier and the apply worker must not be able to read it."""

    _seed(deployment, "a@x.it")

    written = backup(deployment, directory=archive, keep=3, now=NOW)

    assert archive.stat().st_mode & 0o077 == 0
    for path in written:
        assert path.stat().st_mode & 0o077 == 0


def test_restore_brings_back_a_deleted_user(
    deployment: DeploymentConfig, archive: Path
) -> None:
    _seed(deployment, "a@x.it")
    backup(deployment, directory=archive, keep=3, now=NOW)

    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            for user in repo.list_users():
                # The production path: freeze, claim, finalize.
                operation = repo.freeze_user_for_deletion(
                    UserDeletionOperation(
                        id=str(uuid.uuid4()),
                        target_user_id=user.id,
                        created_at=NOW,
                        updated_at=NOW,
                    ),
                    [],
                    at=NOW,
                )
                assert repo.claim_user_deletion(token="t", boot_id="b", now=NOW)
                assert repo.finalize_user_deletion(operation.id, token="t", at=NOW)
    finally:
        store.close()
    assert _emails(deployment) == set()

    restore(deployment, directory=archive, stamp=_stamp(archive))

    assert _emails(deployment) == {"a@x.it"}


def test_restore_bumps_the_session_generation(
    deployment: DeploymentConfig, archive: Path
) -> None:
    """The property that makes a restore safe rather than merely successful:
    a cookie minted after the backup was taken must stop working."""

    _seed(deployment, "a@x.it")
    backup(deployment, directory=archive, keep=3, now=NOW)
    before = _generation(deployment)

    restore(deployment, directory=archive, stamp=_stamp(archive))

    assert _generation(deployment) > before


def test_restoring_a_pre_activation_backup_re_mirrors_the_marker(
    deployment: DeploymentConfig, archive: Path
) -> None:
    """The filesystem sentinel outranks the database (§4.0).

    Without this the box would come back with the sentinel present and no
    database marker — which the startup check deliberately refuses to serve, so
    a restore that skipped this would leave the API down.
    """

    _seed(deployment, "a@x.it")
    backup(deployment, directory=archive, keep=3, now=NOW)  # predates activation

    sentinel = Path(deployment.auth.sentinel_path)
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text(SENTINEL_CONTENT)

    notes = restore(deployment, directory=archive, stamp=_stamp(archive))

    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            assert repo.get_meta(META_ACTIVATION) is not None
    finally:
        store.close()
    assert any("re-mirrored" in note for note in notes), notes


def test_restore_refuses_a_generation_missing_a_member(
    deployment: DeploymentConfig, archive: Path
) -> None:
    """Half a pair is not a state anyone can reason about: identity restored to
    one point in time and the mapping catalog to another."""

    _seed(deployment, "a@x.it")
    backup(deployment, directory=archive, keep=3, now=NOW)
    stamp = _stamp(archive)
    (archive / f"global.sqlite.{stamp}").unlink()

    with pytest.raises(RuntimeError, match="cannot restore"):
        restore(deployment, directory=archive, stamp=stamp)


def test_rotation_keeps_generations_per_member(
    deployment: DeploymentConfig, archive: Path
) -> None:
    """Pruning by a single global count would delete every ``global.sqlite``
    snapshot as soon as ``auth.sqlite`` produced more of them."""

    _seed(deployment, "a@x.it")
    for hour in range(5):
        backup(deployment, directory=archive, keep=2, now=NOW.replace(hour=hour))

    # A bare glob on purpose: it also proves no -wal/-shm sidecar was left
    # behind, which would look like a generation to anything reading this dir.
    assert len(list(archive.glob("auth.sqlite.*"))) == 2
    assert len(list(archive.glob("global.sqlite.*"))) == 2


def test_restore_refuses_while_something_holds_the_lifecycle_lock(
    deployment: DeploymentConfig, archive: Path
) -> None:
    from ghsci.storage.lifecycle_lock import LifecycleLock, LifecycleLockError

    _seed(deployment, "a@x.it")
    backup(deployment, directory=archive, keep=3, now=NOW)
    holder = LifecycleLock.for_global_db(deployment.storage.global_db_path)
    holder.acquire_shared()
    try:
        with pytest.raises(LifecycleLockError):
            restore(deployment, directory=archive, stamp=_stamp(archive))
    finally:
        holder.release()
