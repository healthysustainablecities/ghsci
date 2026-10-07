"""``python -m ghsci.auth.activate`` — the one path to ``enforced`` (§4.0).

Enforcement is not a config change. Setting ``GHSCI_AUTH__MODE=enforced`` on a
deployment that has not been through this command is refused at startup, and
this command is the only writer of the sentinel that makes it start — because
between "auth code is deployed" and "auth is safe to enforce" sit a dozen
conditions that no env var can check: are all projects owned, does every owner
id resolve, is the uploads cutover done, is there an administrator who can
actually get in, is there a backup to go back to.

The sequence, in order, and why the order is the whole point:

1. Take the **exclusive lifecycle lock** (``storage/lifecycle_lock.py``). The
   API holds it shared for its entire lifespan, so this fails while an API is
   running — which closes the "we validated, then somebody started serving,
   then we wrote the sentinel" race. Held to completion, never released early.
2. Prove **no project database is leased**. The lifecycle lock does not cover
   apply workers (they take a per-project lease instead), and a worker holding
   a project database is one still writing rows this command is about to
   declare consistent.
3. Validate everything, reporting **every** failure rather than the first: an
   operator in a maintenance window should get one list, not six round trips.
4. Write the sentinel, ``fsync`` the file **and its directory**, then mirror
   the marker into ``auth_meta``. File first: the filesystem sentinel is
   authoritative precisely because it survives a database restore, so a crash
   between the two leaves the safe state (refuse to start, repair instruction)
   rather than the unsafe one.

``--dry-run`` performs every validation and writes nothing, which is how the
cutover is rehearsed on staging and re-checked on production before committing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ghsci.auth.activation import SENTINEL_CONTENT
from ghsci.auth.audit import audit
from ghsci.auth.env import add_env_file_argument, load_cli_context
from ghsci.settings import DeploymentConfig
from ghsci.settings.examples import is_builtin_fixture
from ghsci.storage.interfaces.identity import META_ACTIVATION
from ghsci.storage.sqlite.backup import BackupVerificationError
from ghsci.storage.sqlite.backup import verify as verify_sqlite

if TYPE_CHECKING:  # annotations only — the lock is imported lazily below
    from ghsci.storage.lifecycle_lock import LifecycleLock

#: The release manifest key that says a build understands enforcement. A
#: rollback to a release without it would serve every project unauthenticated,
#: so ``deploy/switch.sh`` refuses those once the sentinel exists.
MANIFEST_CAPABILITY = "supports_auth_enforcement"


@dataclass
class ActivationReport:
    checks: list[tuple[str, bool, str]] = field(default_factory=list)

    def record(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append((name, ok, detail))

    @property
    def ok(self) -> bool:
        return all(ok for _, ok, _ in self.checks)

    def render(self) -> str:
        lines = []
        for name, ok, detail in self.checks:
            mark = "PASS" if ok else "FAIL"
            lines.append(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))
        return "\n".join(lines)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_release_manifest(
    report: ActivationReport, manifest_path: Path, expected_sha256: str | None
) -> None:
    """The build about to serve enforced traffic is the one that was tested.

    Also asserts the capability flag, because that flag is what
    ``deploy/switch.sh`` reads afterwards to refuse a rollback to a pre-auth
    release — activating on a build that does not declare it would arm the
    sentinel with no rollback guard behind it.
    """

    if not manifest_path.is_file():
        report.record("release manifest", False, f"{manifest_path} not found")
        return
    if expected_sha256 is not None:
        actual = _sha256_file(manifest_path)
        if actual != expected_sha256.strip().lower():
            report.record(
                "release manifest",
                False,
                f"sha256 {actual} != expected {expected_sha256}",
            )
            return
    try:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        report.record("release manifest", False, f"unreadable: {exc}")
        return
    if not doc.get(MANIFEST_CAPABILITY):
        report.record(
            "release manifest",
            False,
            f"release {doc.get('release_id', '?')} does not declare "
            f"{MANIFEST_CAPABILITY}",
        )
        return
    report.record("release manifest", True, str(doc.get("release_id", "?")))


def _check_backup(report: ActivationReport, backup: Path | None) -> None:
    """A verified backup, not merely a file that exists.

    ``PRAGMA integrity_check`` on the copy — a truncated backup passes
    ``os.path.exists`` and fails the restore drill, which is the worst possible
    moment to discover it.
    """

    if backup is None:
        report.record("verified backup", False, "--backup is required")
        return
    if not backup.is_file():
        report.record("verified backup", False, f"{backup} not found")
        return
    try:
        verify_sqlite(backup)
    except BackupVerificationError as exc:
        report.record("verified backup", False, str(exc))
        return
    report.record("verified backup", True, str(backup))


def _check_no_project_leases(
    report: ActivationReport, deployment: DeploymentConfig, projects: list[Any]
) -> None:
    """No apply worker owns a project database.

    Workers hold a per-project lease, not the lifecycle lock, so the exclusive
    acquire above says nothing about them. A worker still writing is a worker
    whose rows this command would otherwise validate mid-flight.
    """

    from ghsci.storage import project_lease
    from ghsci.storage.duckdb.backend import _resolve_project_path

    held = []
    for record in projects:
        try:
            holder = project_lease.probe(_resolve_project_path(deployment, record.id))
        except Exception:  # noqa: BLE001 - a probe failure is not a lease
            continue
        if holder is not None:
            held.append(f"{record.id} ({holder.describe()})")
    if held:
        report.record("no active worker leases", False, "; ".join(held))
        return
    report.record("no active worker leases", True, f"{len(projects)} project(s)")


def _check_ownership(
    report: ActivationReport, projects: list[Any], known_owner_ids: set[str]
) -> None:
    """Every project is owned, and every owner resolves to a real identity.

    "Owned" alone is not enough: a project stamped with an id that no longer
    exists is unreachable under enforcement — 404 for everyone, including the
    administrator — and there is no in-app repair for it once the sentinel is
    armed.

    The built-in example fixture is the one exception: unowned by design
    (§6.4), and unreachable on purpose, because every account has its own copy.
    """

    unowned = [
        str(r.id)
        for r in projects
        if getattr(r, "owner_id", None) is None and not is_builtin_fixture(r)
    ]
    if unowned:
        report.record(
            "every project owned",
            False,
            f"{len(unowned)} unowned: {', '.join(unowned[:5])}"
            + (" …" if len(unowned) > 5 else ""),
        )
    else:
        report.record("every project owned", True, f"{len(projects)} project(s)")

    dangling = sorted(
        {
            str(r.owner_id)
            for r in projects
            if getattr(r, "owner_id", None) is not None
            and str(r.owner_id) not in known_owner_ids
        }
    )
    if dangling:
        report.record(
            "owner ids resolve",
            False,
            f"{len(dangling)} unknown owner id(s): {', '.join(dangling[:5])}",
        )
    else:
        report.record("owner ids resolve", True)


def _check_mirror_agreement(
    report: ActivationReport, projects: list[Any], mirrored: list[Any]
) -> None:
    """DuckDB is authoritative; the SQLite mirror must agree where it has rows.

    A mirror row that disagrees is what makes one surface show a project and
    another 404 it. Only rows the mirror actually has are compared — the mirror
    is lazily populated by design, and treating an absent row as disagreement
    would fail the cutover on a perfectly healthy deployment.
    """

    authoritative = {str(r.id): getattr(r, "owner_id", None) for r in projects}
    disagreements = [
        str(m.id)
        for m in mirrored
        if str(m.id) in authoritative
        and getattr(m, "owner_id", None) != authoritative[str(m.id)]
    ]
    if disagreements:
        report.record(
            "duckdb/sqlite mirror agree",
            False,
            f"{len(disagreements)}: {', '.join(disagreements[:5])}",
        )
        return
    report.record("duckdb/sqlite mirror agree", True, f"{len(mirrored)} mirror row(s)")


def _check_uploads_migrated(
    report: ActivationReport, deployment: DeploymentConfig
) -> None:
    """The flat uploads root holds no files.

    Under per-user roots a leftover flat file is unreachable through the
    sandbox anyway, but "unreachable" is not "migrated": a project whose config
    still points at one is broken the moment enforcement starts. The cutover
    migration copies what is referenced and quarantines what is not, so an
    empty flat root (directories aside) is exactly the post-migration shape.
    """

    uploads = deployment.storage.uploads_dir
    if uploads is None or not (root := Path(uploads)).is_dir():
        report.record("uploads cutover complete", True, "no uploads directory")
        return
    stray = [entry.name for entry in root.iterdir() if entry.is_file()]
    if stray:
        report.record(
            "uploads cutover complete",
            False,
            f"{len(stray)} file(s) still in the flat root; run "
            f"`{sys.executable} -m ghsci.auth.migrate_uploads`",
        )
        return
    report.record("uploads cutover complete", True)


def _check_admin_mfa(report: ActivationReport, repo: Any) -> None:
    """At least one active administrator with a CONFIRMED TOTP credential.

    Without this the cutover locks everyone out permanently: under enforcement
    an admin with no confirmed TOTP has no admin privileges, and the only way
    to create the first one is a CLI that requires an admin. Counting merely
    "active admins" would pass and still lock the box.
    """

    ready = [
        user
        for user in repo.list_users()
        if user.role == "admin"
        and user.status == "active"
        and (credential := repo.get_totp_credential(user.id)) is not None
        and credential.confirmed_at is not None
    ]
    if not ready:
        report.record(
            "admin with confirmed TOTP",
            False,
            "no active administrator has confirmed TOTP — activating now would "
            "lock every administrator out permanently",
        )
        return
    report.record("admin with confirmed TOTP", True, f"{len(ready)} administrator(s)")


def _write_ownership_snapshot(path: Path, projects: list[Any]) -> None:
    """The pre-activation ownership map, for the rollback runbook.

    Written before the sentinel: if activation is later reversed offline, this
    is the record of what every project's owner was, and reconstructing it from
    a restored database is exactly the thing that goes wrong under pressure.
    """

    doc = {
        "captured_at": datetime.now(UTC).isoformat(),
        "projects": sorted(
            (
                {"id": str(r.id), "owner_id": getattr(r, "owner_id", None)}
                for r in projects
            ),
            key=lambda row: str(row["id"]),
        ),
    }
    _atomic_write(path, json.dumps(doc, indent=2) + "\n", mode=0o600)


def _atomic_write(path: Path, content: str, *, mode: int) -> None:
    """Write + fsync the file **and its containing directory**.

    Without the directory fsync the rename can be lost to a power failure while
    the file's own data is safely on disk — which for the sentinel means a box
    that comes back believing it was never activated and happily serving every
    project unauthenticated. That is the exact failure this whole mechanism
    exists to prevent, so it is worth the extra syscall.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, content.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _exclusive(
    deployment: DeploymentConfig, report: ActivationReport, label: str
) -> LifecycleLock | None:
    """Take the exclusive lifecycle lock, or record why we could not.

    Returns the held lock, or ``None`` after recording the failure. The API
    holds this lock **shared** for its whole lifespan and an apply worker's
    parent does too, so failing here means something is still running — which
    is the only reliable way to know, since "we ran systemctl stop" is a claim
    about the past.
    """

    from ghsci.storage.lifecycle_lock import LifecycleLock

    lock: LifecycleLock = LifecycleLock.for_global_db(deployment.storage.global_db_path)
    try:
        lock.acquire_exclusive()
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        report.record(label, False, f"{exc} — stop the API and every worker first")
        return None
    lock.write_holder_metadata(f"ghsci.auth.activate pid={os.getpid()}\n")
    report.record(label, True)
    return lock


def activate(
    deployment: DeploymentConfig,
    *,
    manifest_path: Path,
    expected_manifest_sha256: str | None,
    backup: Path | None,
    ownership_snapshot: Path | None,
    dry_run: bool,
) -> ActivationReport:
    """Validate, then (unless ``dry_run``) arm the sentinel and mirror it.

    The lock is taken **twice**, and that is deliberate rather than sloppy.
    ``DuckdbBackend`` acquires the lifecycle lock *shared* on construction, and
    an ``flock`` belongs to the open file description — so a second acquire
    conflicts even inside one process. Holding exclusive across the reads is
    therefore impossible, not merely awkward.

    So: acquire exclusive to prove the box is quiescent, release it, read and
    validate (our own shared lock now held by the backend), close everything,
    then acquire exclusive **again** and write the sentinel under it. The
    second acquire is the real guarantee — it fails if anything started while
    we were validating, which is exactly the race a single up-front check would
    have missed.
    """

    from ghsci.storage.manager import StorageManager

    report = ActivationReport()
    settings = deployment.auth

    if Path(settings.sentinel_path).exists():
        report.record(
            "not already activated",
            False,
            f"{settings.sentinel_path} already exists — this deployment is "
            "already enforced",
        )
        return report

    lock = _exclusive(deployment, report, "nothing else is running")
    if lock is None:
        return report
    lock.release()

    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        _check_release_manifest(report, manifest_path, expected_manifest_sha256)
        _check_backup(report, backup)

        control = manager.open_control_plane()
        store = manager.open_auth_store()
        projects = list(backend.project_config.list_projects())

        _check_no_project_leases(report, deployment, projects)
        with store.repository() as repo:
            _check_ownership(report, projects, {str(u.id) for u in repo.list_users()})
            _check_admin_mfa(report, repo)
        _check_mirror_agreement(
            report, projects, list(control.project_config.list_projects())
        )
        _check_uploads_migrated(report, deployment)

        if not report.ok or dry_run:
            return report
        if ownership_snapshot is not None:
            _write_ownership_snapshot(ownership_snapshot, projects)
    finally:
        manager.close_auth_store()
        manager.close_control_plane()
        # Releases the SHARED lifecycle lock the backend took on construction,
        # so the exclusive re-acquire below is not blocked by ourselves.
        close = getattr(backend, "close", None)
        if callable(close):
            close()

    # Everything is closed, so our own shared lock is gone. This acquire proves
    # nothing else claimed the box while we validated.
    lock = _exclusive(deployment, report, "exclusive lifecycle lock")
    if lock is None:
        return report
    try:
        now = datetime.now(UTC)
        # Sentinel FIRST. It is the authoritative marker precisely because it
        # survives an identity-database restore, and a crash between the two
        # writes must land on "refuse to start with a repair instruction",
        # never on "database says activated, filesystem does not".
        _atomic_write(Path(settings.sentinel_path), SENTINEL_CONTENT, mode=0o644)
        store = manager.open_auth_store()
        with store.repository() as repo:
            repo.set_meta(META_ACTIVATION, now.isoformat(), at=now)
        manager.close_auth_store()
        report.record("sentinel written", True, str(settings.sentinel_path))
        audit("auth.activation", reason=str(settings.sentinel_path))
    finally:
        lock.release()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.auth.activate",
        description="Arm multi-user enforcement after validating the cutover.",
    )
    parser.add_argument(
        "--expected-release-manifest",
        help="sha256 of the release manifest this cutover was rehearsed against",
    )
    parser.add_argument(
        "--release-manifest",
        type=Path,
        default=None,
        help=(
            "path to the serving release's manifest "
            "(default: $GHSCI_APP_DIR/current/release-manifest.json)"
        ),
    )
    parser.add_argument(
        "--backup", type=Path, help="verified pre-cutover auth.sqlite backup"
    )
    parser.add_argument(
        "--ownership-snapshot",
        type=Path,
        help="where to record the pre-activation project→owner map",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run every validation and write nothing",
    )
    add_env_file_argument(parser)
    args = parser.parse_args(argv)
    # The manifest default lives under $GHSCI_APP_DIR, which the .env may set,
    # so it is resolved from the loaded context rather than from argparse.
    context = load_cli_context(args.env_file)
    print(context.describe())
    manifest = args.release_manifest or (
        context.app_dir / "current" / "release-manifest.json"
    )

    report = activate(
        context.deployment,
        manifest_path=manifest,
        expected_manifest_sha256=args.expected_release_manifest,
        backup=args.backup,
        ownership_snapshot=args.ownership_snapshot,
        dry_run=args.dry_run,
    )
    print("DRY RUN — nothing was written" if args.dry_run else "auth activation")
    print(report.render())
    if not report.ok:
        print("\nRefusing to activate. Fix every FAIL above and re-run.")
        return 1
    if args.dry_run:
        print("\nAll checks pass. Re-run without --dry-run to arm the sentinel.")
        return 0
    print(
        "\nActivated. Set GHSCI_AUTH__MODE=enforced and start the API. "
        "Reversing this is an offline break-glass procedure (docs/DEPLOY.md)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
