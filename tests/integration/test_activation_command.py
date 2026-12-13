"""Tier 4 — ``python -m ghsci.auth.activate``: what it refuses (§4.0).

Activation is a one-way door — after it, ``disabled`` and ``bootstrap`` refuse
to start and a pre-auth release cannot be switched to. So the interesting
assertions are all refusals, and each one names a way a deployment could be
bricked or exposed if the command were merely optimistic:

- a running API (the lock) → validation raced by live traffic
- an unowned project → unreachable for everyone once enforcement starts
- an owner id with no identity → same, and unrepairable in-app
- a stray flat upload → a project whose config points at a file nobody can read
- no confirmed-TOTP admin → **every** administrator locked out permanently
- a missing or corrupt backup → no way back

The happy path asserts the two markers land in the right order, with the
filesystem sentinel authoritative.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghsci.api.builtin_examples import (
    ensure_builtin_example,
    reconcile_builtin_examples,
)
from ghsci.auth.activate import activate
from ghsci.auth.bootstrap import _adopt_unowned
from ghsci.settings import DeploymentConfig
from ghsci.settings.examples import BUILTIN_EXAMPLES, is_builtin_fixture
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import META_ACTIVATION
from ghsci.storage.manager import StorageManager
from ghsci.storage.sqlite.auth_store import default_auth_db_path
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.integration

NOW = datetime(2026, 8, 9, 9, 0, tzinfo=UTC)


def _manifest(path: Path, *, supports: bool = True) -> Path:
    path.write_text(
        json.dumps({"release_id": "r1", "supports_auth_enforcement": supports}) + "\n"
    )
    return path


def _backup(path: Path) -> Path:
    """A real, structurally sound SQLite file — integrity_check must pass."""

    from ghsci.storage.sqlite.backup import online_backup

    source = path.with_name("source.sqlite")
    import sqlite3  # noqa: TID251 - building a fixture file, not domain code

    con = sqlite3.connect(str(source))
    con.execute("CREATE TABLE IF NOT EXISTS t (x INTEGER)")
    con.commit()
    con.close()
    online_backup(source, path)
    return path


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    data = tmp_path / "data"
    data.mkdir()
    (data / "uploads").mkdir()
    return DeploymentConfig(
        storage={"data_dir": data, "uploads_dir": data / "uploads"},
        auth={
            "mode": "bootstrap",
            "secret_key": "x" * 48,
            "sentinel_path": tmp_path / "sentinel" / ".auth-enforced",
        },
    )


def _admin(deployment: DeploymentConfig, *, confirmed: bool = True) -> str:
    """Create an active admin, optionally with a confirmed TOTP credential."""

    from ghsci.storage.sqlite.auth_store import AuthStore

    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            user = repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email="boss@x.it",
                email_normalized="boss@x.it",
                email_verified=True,
                display_name=None,
                password_hash="argon2-ish",
                role="admin",
                created_at=NOW,
            )
            repo.upsert_totp_credential(
                user_id=user.id,
                secret_ciphertext=b"ct",
                key_version="1",
                created_at=NOW,
            )
            if confirmed:
                repo.confirm_totp(user.id, NOW)
        return str(user.id)
    finally:
        store.close()


def _project(deployment: DeploymentConfig, *, owner_id: str | None) -> str:
    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        project_id = uuid.uuid4()
        backend.project_config.save_draft(
            project_id,
            name="LP",
            codename="lp",
            config={},
            create_if_absent=True,
            owner_id=owner_id,
        )
        return str(project_id)
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()


def _run(deployment: DeploymentConfig, tmp_path: Path, **overrides: object):
    kwargs: dict[str, object] = {
        "manifest_path": _manifest(tmp_path / "release-manifest.json"),
        "expected_manifest_sha256": None,
        "backup": _backup(tmp_path / "auth.backup.sqlite"),
        "ownership_snapshot": tmp_path / "ownership.json",
        "dry_run": False,
    }
    kwargs.update(overrides)
    return activate(deployment, **kwargs)  # type: ignore[arg-type]


def _failed(report) -> list[str]:  # type: ignore[no-untyped-def]
    return [name for name, ok, _ in report.checks if not ok]


# --- the happy path --------------------------------------------------


def test_activation_writes_the_sentinel_then_mirrors_the_marker(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)

    report = _run(deployment, tmp_path)

    assert report.ok, report.render()
    sentinel = Path(deployment.auth.sentinel_path)
    assert sentinel.is_file()

    from ghsci.storage.sqlite.auth_store import AuthStore

    store = AuthStore(default_auth_db_path(deployment))
    try:
        with store.repository() as repo:
            assert repo.get_meta(META_ACTIVATION) is not None
    finally:
        store.close()


def test_the_ownership_snapshot_records_the_pre_activation_map(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    project_id = _project(deployment, owner_id=owner)

    _run(deployment, tmp_path)

    doc = json.loads((tmp_path / "ownership.json").read_text())
    assert doc["projects"] == [{"id": project_id, "owner_id": owner}]


def test_dry_run_validates_and_writes_nothing(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)

    report = _run(deployment, tmp_path, dry_run=True)

    assert report.ok, report.render()
    assert not Path(deployment.auth.sentinel_path).exists()
    assert not (tmp_path / "ownership.json").exists()


def test_the_cutover_completes_beside_the_builtin_example(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    """Boot seeds the unowned ``las-palmas`` fixture, and the admin's accepted
    invite gave them their own ``las-palmas``. ``--adopt-unowned`` used to adopt
    the fixture too, which collided on the per-owner codename key and rolled the
    whole adoption back, so activation then refused every unowned project."""

    owner = _admin(deployment)
    legacy = _project(deployment, owner_id=None)
    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        reconcile_builtin_examples(backend, make_control_plane(tmp_path))  # every boot
        ensure_builtin_example(backend, owner)  # the admin's invite acceptance
        fixtures = [
            p for p in backend.project_config.list_projects() if is_builtin_fixture(p)
        ]
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()

    assert _adopt_unowned(deployment, owner) == 0
    report = _run(deployment, tmp_path)

    assert report.ok, report.render()
    doc = json.loads((tmp_path / "ownership.json").read_text())
    owners = {row["id"]: row["owner_id"] for row in doc["projects"]}
    assert len(fixtures) == len(BUILTIN_EXAMPLES)
    for fixture in fixtures:
        assert owners.pop(str(fixture.id)) is None  # unowned by design (§6.4)
    assert owners[legacy] == owner
    assert set(owners.values()) == {owner}  # the admin's own copy included


# --- the refusals ----------------------------------------------------


def test_an_unowned_project_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    _admin(deployment)
    _project(deployment, owner_id=None)

    report = _run(deployment, tmp_path)

    assert "every project owned" in _failed(report)
    assert not Path(deployment.auth.sentinel_path).exists()


def test_an_owner_id_with_no_identity_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    """The subtle one: the project IS owned, by somebody who does not exist.

    Under enforcement that project 404s for every user including the admin,
    and there is no in-app repair once the sentinel is armed.
    """

    _admin(deployment)
    _project(deployment, owner_id=str(uuid.uuid4()))

    report = _run(deployment, tmp_path)

    assert "owner ids resolve" in _failed(report)


def test_no_confirmed_totp_admin_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment, confirmed=False)
    _project(deployment, owner_id=owner)

    report = _run(deployment, tmp_path)

    assert "admin with confirmed TOTP" in _failed(report)


def test_a_stray_flat_upload_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)
    (Path(deployment.storage.uploads_dir) / "left-behind.gpkg").write_bytes(b"x")

    report = _run(deployment, tmp_path)

    assert "uploads cutover complete" in _failed(report)


def test_a_missing_backup_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)

    report = _run(deployment, tmp_path, backup=None)

    assert "verified backup" in _failed(report)


def test_a_corrupt_backup_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)
    truncated = tmp_path / "truncated.sqlite"
    truncated.write_bytes(b"SQLite format 3\x00" + b"\x00" * 32)

    report = _run(deployment, tmp_path, backup=truncated)

    assert "verified backup" in _failed(report)


def test_a_release_without_the_capability_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    """Activating on a build that does not declare the flag would arm the
    sentinel with no rollback guard behind it — switch.sh reads that flag."""

    owner = _admin(deployment)
    _project(deployment, owner_id=owner)
    manifest = _manifest(tmp_path / "old-manifest.json", supports=False)

    report = _run(deployment, tmp_path, manifest_path=manifest)

    assert "release manifest" in _failed(report)


def test_a_manifest_hash_mismatch_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)

    report = _run(deployment, tmp_path, expected_manifest_sha256="0" * 64)

    assert "release manifest" in _failed(report)


def test_a_held_lifecycle_lock_refuses_activation(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    """A running API holds the lock shared. This is the stop-the-API check —
    and it is a real lock rather than a "did you remember to?" prompt."""

    from ghsci.storage.lifecycle_lock import LifecycleLock

    owner = _admin(deployment)
    _project(deployment, owner_id=owner)
    holder = LifecycleLock.for_global_db(deployment.storage.global_db_path)
    holder.acquire_shared()
    try:
        report = _run(deployment, tmp_path)
    finally:
        holder.release()

    assert "nothing else is running" in _failed(report)
    assert not Path(deployment.auth.sentinel_path).exists()


def test_activating_twice_is_refused(
    deployment: DeploymentConfig, tmp_path: Path
) -> None:
    owner = _admin(deployment)
    _project(deployment, owner_id=owner)
    assert _run(deployment, tmp_path).ok

    second = _run(deployment, tmp_path)

    assert "not already activated" in _failed(second)
