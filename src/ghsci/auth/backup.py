"""``python -m ghsci.auth.backup`` / ``… .restore`` — identity backups (§9.5).

Two databases, not one. ``auth.sqlite`` is the obvious one; ``global.sqlite``
(the control plane) is the non-obvious one, and leaving it out silently breaks
the restore: it holds the ``legacy_upload_mapping`` catalog, which is the only
thing that can tell whether a path referenced by an immutable historical
snapshot belongs to the user asking for it. Restore identity without the
catalog and those snapshots are either unreadable or — far worse — resolvable
by the wrong person.

Taken with SQLite's **online backup API** rather than a file copy, so a running
API needs no downtime and a partially-written page can never reach the archive.
Then: ``integrity_check`` on the copy → ``fsync`` → atomic rename → ``0600``
→ prune. Nothing becomes "the backup" until it has been verified, because a
corrupt file under the right name is worse than no file at all.

Restore is a **separate command** and it is the only supported path, because
copying the file back by hand skips the two things that make a restore safe:
bumping the session generation (every session issued after the backup was taken
must stop working — those are exactly the sessions whose users may since have
been disabled) and re-mirroring the activation marker from the sentinel (a
pre-activation backup otherwise leaves the store looking un-activated, which is
a startup refusal by design).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from ghsci.auth.activation import sentinel_present
from ghsci.auth.audit import audit
from ghsci.auth.env import add_env_file_argument, load_cli_context
from ghsci.settings import DeploymentConfig
from ghsci.storage.interfaces.identity import META_ACTIVATION
from ghsci.storage.sqlite.backup import online_backup as _online_backup
from ghsci.storage.sqlite.backup import verify as _verify

#: What gets backed up, and the basename each lands under in the archive dir.
#: ``global.sqlite`` is here for the mapping catalog — see the module docstring.
BACKUP_MEMBERS = ("auth.sqlite", "global.sqlite")


def default_archive_dir() -> Path:
    """Outside ``data_dir`` so a factory reset cannot take the backups with it.

    A function, not a constant: ``GHSCI_BACKUP_DIR`` may arrive from the
    deployment's ``.env``, which the CLI loads *after* argparse is built — an
    import-time constant would freeze the pre-``.env`` default and quietly
    write backups somewhere nobody looks. Shared with ``ghsci.auth.restore``.
    """

    return Path(os.environ.get("GHSCI_BACKUP_DIR", "/opt/ghsci/backups/auth"))


_STAMP = "%Y%m%dT%H%M%SZ"
#: Matches exactly what ``_STAMP`` produces. A bare ``f"{name}.*"`` glob also
#: matches the ``-wal`` / ``-shm`` sidecars SQLite creates beside a file it
#: opens, which made rotation count sidecars as generations and made "restore
#: the newest" resolve to one.
_GENERATION = re.compile(r"^\d{8}T\d{6}Z$")


def _generations_of(directory: Path, name: str) -> list[Path]:
    """Real snapshots of ``name``, newest first — sidecars and partials excluded."""

    return sorted(
        (
            path
            for path in directory.glob(f"{name}.*")
            if _GENERATION.match(path.name.removeprefix(f"{name}."))
        ),
        reverse=True,
    )


def _drop_sidecars(path: Path) -> None:
    """Remove the ``-wal``/``-shm`` files SQLite leaves beside ``path``.

    The archived copy is checkpointed and self-contained, so these hold
    nothing — but leaving them turns every backup into three files, two of
    which look like snapshots to anything globbing the directory.
    """

    for suffix in ("-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def _members(deployment: DeploymentConfig) -> list[tuple[str, Path]]:
    from ghsci.storage.sqlite.auth_store import default_auth_db_path
    from ghsci.storage.sqlite.backend import default_control_db_path

    return [
        ("auth.sqlite", default_auth_db_path(deployment)),
        ("global.sqlite", default_control_db_path(deployment)),
    ]


def _fsync(path: Path) -> None:
    """Flush ``path`` to disk. Works for a file or a directory — fsyncing the
    containing directory is what makes the rename itself durable, and it is the
    half most often forgotten."""

    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def backup(
    deployment: DeploymentConfig, *, directory: Path, keep: int, now: datetime
) -> list[Path]:
    """Write one verified snapshot per member; prune to ``keep`` generations."""

    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    stamp = now.strftime(_STAMP)
    written: list[Path] = []

    for name, source in _members(deployment):
        if not source.is_file():
            continue
        final = directory / f"{name}.{stamp}"
        staging = final.with_name(final.name + ".partial")
        staging.unlink(missing_ok=True)
        _drop_sidecars(staging)
        _online_backup(source, staging)
        # Verify BEFORE the rename: until it passes, the file carries a name
        # nothing looks for, so a failure here leaves the previous good backup
        # as the newest one rather than shadowing it with a broken file.
        _verify(staging)
        # AFTER the last open, not before: even a read-only connection to a
        # WAL database recreates the -shm sidecar, so dropping them earlier
        # leaves one behind under the final name.
        _drop_sidecars(staging)
        os.chmod(staging, 0o600)
        _fsync(staging)
        os.replace(staging, final)
        _fsync(directory)
        written.append(final)

    _prune(directory, keep=keep)
    audit("auth.backup", reason=str(directory))
    return written


def _prune(directory: Path, *, keep: int) -> None:
    """Keep the newest ``keep`` generations of each member.

    Per member, not per directory: pruning by a single global count would
    delete every ``global.sqlite`` snapshot the moment ``auth.sqlite`` produced
    more of them, leaving pairs that cannot be restored together.
    """

    for name in BACKUP_MEMBERS:
        for stale in _generations_of(directory, name)[keep:]:
            stale.unlink(missing_ok=True)


def restore(deployment: DeploymentConfig, *, directory: Path, stamp: str) -> list[str]:
    """Restore one generation, then re-establish the two post-restore invariants.

    Returns the human-readable notes to print. Raises if a member is missing or
    fails verification — a half-restored pair is not a state anyone can reason
    about.
    """

    from ghsci.storage.lifecycle_lock import LifecycleLock

    sources = [(name, directory / f"{name}.{stamp}") for name in BACKUP_MEMBERS]
    for name, path in sources:
        if not path.is_file():
            raise RuntimeError(f"{path} not found — cannot restore {name} alone")
        _verify(path)
        _drop_sidecars(path)  # verifying reopened the archive; leave it clean

    lock = LifecycleLock.for_global_db(deployment.storage.global_db_path)
    lock.acquire_exclusive()  # refuses while an API or worker is running
    notes: list[str] = []
    try:
        targets = dict(_members(deployment))
        for name, source in sources:
            destination = targets[name]
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging = destination.with_name(destination.name + ".restoring")
            _drop_sidecars(staging)
            _online_backup(source, staging)
            _verify(staging)
            _drop_sidecars(staging)
            os.chmod(staging, 0o600)
            _fsync(staging)
            # WAL/SHM belong to the file being replaced; leaving them would let
            # SQLite replay a journal against a database it no longer describes.
            _drop_sidecars(destination)
            os.replace(staging, destination)
            _fsync(destination.parent)
            notes.append(f"restored {name} from {source.name}")

        from ghsci.storage.sqlite.auth_store import AuthStore, default_auth_db_path

        store = AuthStore(default_auth_db_path(deployment))
        try:
            now = datetime.now(UTC)
            with store.repository() as repo:
                generation = repo.bump_generation(at=now)
                notes.append(
                    f"session generation bumped to {generation} — every session "
                    "issued before this restore is now invalid"
                )
                if sentinel_present(deployment.auth) and (
                    repo.get_meta(META_ACTIVATION) is None
                ):
                    # A pre-activation backup restored onto an activated box.
                    # The sentinel is authoritative, so re-mirror rather than
                    # leaving a store the API refuses to serve.
                    repo.set_meta(META_ACTIVATION, now.isoformat(), at=now)
                    notes.append(
                        "activation marker re-mirrored from the sentinel "
                        "(the backup predates activation)"
                    )
        finally:
            store.close()
    finally:
        lock.release()
    audit("auth.restore", reason=stamp)
    return notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.auth.backup",
        description="Take a verified identity backup (auth.sqlite + global.sqlite).",
    )
    parser.add_argument(
        "--directory",
        type=Path,
        default=None,
        help="archive directory (outside data_dir; survives factory reset)",
    )
    parser.add_argument(
        "--keep", type=int, default=14, help="generations to retain per member"
    )
    add_env_file_argument(parser)
    args = parser.parse_args(argv)
    context = load_cli_context(args.env_file)

    written = backup(
        context.deployment,
        directory=args.directory or default_archive_dir(),
        keep=args.keep,
        now=datetime.now(UTC),
    )
    if not written:
        print("nothing to back up (no identity databases exist yet)")
        return 0
    for path in written:
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
