"""Cross-process ownership of one per-project DuckDB file.

DuckDB permits exactly one process to hold a database file read-write, and while
it does, opens from every other process fail — including read-only ones. Verified
against the pinned 1.5.5, because the behaviour is easy to assume wrongly:

===================  ==============================  =========
Holder               Second process attempts         Result
===================  ==============================  =========
read-write           read-write                      refused
read-write           ``read_only=True``              refused
read-write           ``access_mode='READ_ONLY'``     refused
read-only            read-only                       succeeds
read-only            read-write                      refused
===================  ==============================  =========

So ownership is exclusive in *both* directions: the API cannot keep serving reads
read-only while a worker ingests, and a read-only handle in the API would equally
lock the worker out. There is one owner at a time, and the only question is how it
is handed over.

DuckDB offers no help with that — the configuration reference has no lock timeout,
no lock-wait and no retry setting — so the handover is arbitrated here, with the
advisory ``flock`` the repo already uses for the global database's lifecycle
(``storage/lifecycle_lock``). ``flock`` is the right primitive for one specific
reason: **the kernel releases it when the holding process dies**, however it dies.
An orphaned worker's claim therefore evaporates on its own, with no pidfile, no
liveness probe, and no reaper to rot.

Two locks, both ``LOCK_EX`` and both non-blocking — nothing here ever waits in the
kernel, because a blocking acquire taken under the backend's mutex would be a
deadlock waiting to happen. All waiting is done by ``ghsci.retrying``.

``<db>.ghsci-owner.lock``
    Held for as long as a process has the DuckDB file open read-write.

``<db>.ghsci-handoff.lock``
    Held by the launcher from *before* it drops the API's handle until the worker
    it spawned is gone, so the file is never briefly unclaimed. The launcher does
    not release it — it passes the descriptor to the child (``pass_fds``) and
    detaches, and the kernel does the rest. See :class:`ProjectDbHandoff`.

Both are advisory: they stop code that asks. They do **not** stop an ``rmtree``,
so anything deleting a project's files must take the owner lease and hold it
across the wipe rather than assume the lease protects the directory.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

from ghsci.retrying import RetryPolicy
from ghsci.storage.errors import ProjectDbUnavailableError
from ghsci.storage.lifecycle_lock import (
    LifecycleLock,
    LifecycleLockError,
    read_holder_metadata,
)

__all__ = [
    "LEASE_ACQUIRE_POLICY",
    "LeaseHolder",
    "ProjectDbBusy",
    "ProjectDbHandoff",
    "ProjectDbLease",
    "handoff_claim_path",
    "is_lease_sidecar",
    "network_filesystem_warning",
    "owner_lease_path",
    "probe",
]

_OWNER_SUFFIX = ".ghsci-owner.lock"
_HANDOFF_SUFFIX = ".ghsci-handoff.lock"

# What a worker waits out while acquiring: 8 attempts over ~17.8s worst case
# (~8.9s expected under full jitter). Sized for the cases that actually contend —
# a `uvicorn --reload` overlap where the previous worker has not yet seen its
# parent-liveness EOF, and the kernel's lag releasing DuckDB's own lock after a
# close. A hold that outlasts this is not the handover race; it is a stuck
# process, and reporting it with the holder's PID beats hanging on it.
LEASE_ACQUIRE_POLICY = RetryPolicy(
    max_attempts=8,
    initial_delay_seconds=0.25,
    backoff_multiplier=2.0,
    maximum_delay_seconds=5.0,
    jitter=True,
)


# Filesystems where neither DuckDB's lock nor ``flock`` can be trusted. The
# official concurrency docs warn about exactly this ("exercise extra caution when
# accessing a DuckDB database file in a shared directory ... or on network
# attached storage"), and the failure mode is the worst kind: `flock` over NFS is
# emulated or silently degraded depending on the mount, so two processes can both
# believe they hold the lease. No error, no symptom — just corruption later.
_NETWORK_FILESYSTEMS = frozenset(
    {"nfs", "nfs4", "smbfs", "cifs", "afpfs", "fuse.sshfs", "webdav", "ftp"}
)


def network_filesystem_warning(data_dir: Path | str) -> str | None:
    """Name the filesystem under ``data_dir`` if locks cannot be trusted there.

    Returns ``None`` when the storage is safe (or when the platform will not tell
    us, which is not evidence of a problem). Best-effort and never raises: this
    reports a risk, and a reporting failure must not become an outage.
    """
    try:
        import subprocess  # noqa: PLC0415 - only on the startup path

        path = Path(data_dir)
        while not path.exists() and path != path.parent:
            path = path.parent
        result = subprocess.run(  # noqa: S603
            ["/bin/df", "-P", "-T", str(path)]
            if os.uname().sysname == "Linux"
            else ["/usr/sbin/diskutil", "info", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        text = (result.stdout or "").lower()
        for fs in _NETWORK_FILESYSTEMS:
            if fs in text:
                return fs
    except Exception:  # noqa: BLE001 - a risk report must never be the risk
        return None
    return None


def owner_lease_path(project_db_path: Path | str) -> Path:
    """``…/project.duckdb`` → ``…/project.duckdb.ghsci-owner.lock``.

    Appended to the whole filename, matching ``lifecycle_lock_path``: replacing the
    suffix instead would collide across two databases in one directory.
    """
    return Path(f"{project_db_path}{_OWNER_SUFFIX}")


def handoff_claim_path(project_db_path: Path | str) -> Path:
    """``…/project.duckdb`` → ``…/project.duckdb.ghsci-handoff.lock``."""
    return Path(f"{project_db_path}{_HANDOFF_SUFFIX}")


def is_lease_sidecar(path: Path) -> bool:
    """Whether ``path`` is one of this module's lock files.

    Used by the project-data wipe, which must leave these in place: unlinking a
    flocked file orphans the lock on an unnamed inode while the next acquirer
    creates a *fresh* inode and takes a lock that excludes nobody — two owners,
    no error, no way to notice.
    """
    return path.name.endswith((_OWNER_SUFFIX, _HANDOFF_SUFFIX))


@dataclass(frozen=True)
class LeaseHolder:
    """Best-effort description of whoever holds a lease.

    Every field is a hint. The metadata is read without taking the lock (taking it
    is precisely what failed), so it can be stale or torn, and ``pid`` may have
    been recycled by the OS. Good enough to put in an error message or a log line;
    never good enough to decide anything.
    """

    pid: int | None = None
    role: str | None = None
    argv0: str | None = None
    acquired_at: str | None = None
    alive: bool = False

    def describe(self) -> str:
        """One human-readable clause for an error message."""
        if self.pid is None:
            return "held by another process"
        detail = []
        if self.role:
            detail.append(f"role={self.role}")
        if self.argv0:
            detail.append(self.argv0)
        if self.acquired_at:
            # How long it has been held is what tells an operator whether this is
            # a handover they should wait out or a wedge they should go look at.
            detail.append(f"since {self.acquired_at}")
        if not self.alive:
            detail.append("no longer running")
        head = f"held by PID {self.pid}"
        # Guard the parenthetical: with no metadata sidecar the old unconditional
        # form rendered the bare "held by PID 1234 ()".
        return f"{head} ({', '.join(detail)})" if detail else head


class ProjectDbBusy(ProjectDbUnavailableError):
    """Another process owns this project's database, or is about to.

    Distinct from ``DbLockedError`` on purpose: this one is raised *before* DuckDB
    is touched, which is the whole point of the gate. Callers that can say
    something better translate it at the boundary (``_exclusive_project_files``
    turns it into ``ProjectInUseError`` with the holder named); the rest let it
    travel, as every ``ProjectDbUnavailableError`` does — it reaches the generic
    handler as a retryable 409 instead of the 500 catch-all that a bare
    ``RuntimeError`` fell through to.
    """

    code = "project_db_busy"

    def __init__(self, message: str, *, holder: LeaseHolder | None = None) -> None:
        super().__init__(
            message, context={"holder": holder.describe()} if holder else None
        )
        self.holder = holder


def _pid_alive(pid: int | None) -> bool:
    """Whether ``pid`` currently exists. Best-effort, never raises.

    Subject to PID reuse, so this may say "alive" about an unrelated process. That
    is tolerable for a diagnostic and is exactly why nothing in this module *acts*
    on the answer — see the module docstring on why the kernel, not this function,
    is what actually cleans up after a dead holder.
    """
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        # Running, but not ours to signal.
        return True
    return True


def _read_holder(lock_path: Path) -> LeaseHolder:
    """Parse a lock file's metadata line. Never raises; unreadable → empty holder."""
    raw = read_holder_metadata(lock_path)
    if not raw:
        return LeaseHolder()
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return LeaseHolder()
        pid = data.get("pid")
        pid = int(pid) if isinstance(pid, int | str) and str(pid).isdigit() else None
        return LeaseHolder(
            pid=pid,
            role=_as_str(data.get("role")),
            argv0=_as_str(data.get("argv0")),
            acquired_at=_as_str(data.get("acquired_at")),
            alive=_pid_alive(pid),
        )
    except (ValueError, TypeError):
        return LeaseHolder()


def _as_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _holder_metadata(role: str) -> str:
    import sys

    return json.dumps(
        {
            "pid": os.getpid(),
            "role": role,
            "argv0": (sys.argv[0] if sys.argv else None),
            "acquired_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    )


class _FlockHold:
    """Shared mechanics for the two claims: acquire exclusively, stamp, tear down."""

    def __init__(self, project_db_path: Path | str, *, role: str) -> None:
        self._project_db_path = Path(project_db_path)
        self._role = role
        self._lock_path = self._path_for(self._project_db_path)
        self._lock = LifecycleLock(self._lock_path)

    @staticmethod
    def _path_for(project_db_path: Path) -> Path:  # pragma: no cover - overridden
        raise NotImplementedError

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @property
    def fd(self) -> int | None:
        """The held descriptor, for ``subprocess`` ``pass_fds``. ``None`` if free."""
        return self._lock.fd

    def acquire(self) -> None:
        """Take the claim, non-blocking. ``ProjectDbBusy`` if somebody else has it."""
        try:
            self._lock.acquire_exclusive()
        except LifecycleLockError as exc:
            holder = _read_holder(self._lock_path)
            raise ProjectDbBusy(
                f"project database at {self._project_db_path} is {holder.describe()}",
                holder=holder,
            ) from exc
        self._lock.write_holder_metadata(_holder_metadata(self._role))

    def release(self) -> None:
        """Unlock and close. Idempotent; never raises."""
        self._lock.release()

    def holder(self) -> LeaseHolder | None:
        """Who holds this claim, or ``None`` if it is free. Never raises."""
        return probe_path(self._lock_path)

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


class ProjectDbLease(_FlockHold):
    """Ownership of a project's DuckDB file, held for as long as it is open.

    Taken by whoever is about to call ``duckdb.connect`` read-write — the API for
    the life of a cached handle, the worker for its whole run — and released only
    *after* the connection is closed, so the file is never advertised as free
    while DuckDB still has it.
    """

    @staticmethod
    def _path_for(project_db_path: Path) -> Path:
        return owner_lease_path(project_db_path)


class ProjectDbHandoff(_FlockHold):
    """The launcher's claim on a project, transferable to the worker it spawns.

    Covers the window that has no other owner: the launcher must drop the API's
    handle *before* the worker can open the file, and a read landing in that gap
    would re-open it read-write in the API and cache it — which is what makes the
    worker's exclusive open fail and takes the ingest down with it.

    Rather than release-and-hope, the claim is handed to the child by descriptor
    inheritance (``pass_fds``). Parent and child then share one open file
    description, so the lock stays held continuously across the spawn and dies with
    the child — including on ``SIGKILL``. No handshake, no timer, no window.

    Which makes the teardown asymmetric, and it matters:

    - success → :meth:`detach` (close only; the child keeps the lock);
    - failure → :meth:`release` (unlock; nobody is holding it).

    Calling ``release`` on the success path would drop the claim for the child too
    — ``LOCK_UN`` applies to the shared description — silently reopening the race.
    """

    def __init__(self, project_db_path: Path | str, *, role: str = "launcher") -> None:
        super().__init__(project_db_path, role=role)

    @staticmethod
    def _path_for(project_db_path: Path) -> Path:
        return handoff_claim_path(project_db_path)

    def detach(self) -> None:
        """Give up our descriptor while leaving the claim held by the child."""
        self._lock.detach()


def probe_path(lock_path: Path) -> LeaseHolder | None:
    """Who holds the lock at ``lock_path``, or ``None`` if it is free.

    Read-only in the strictest sense: opens ``O_RDONLY`` with no ``O_CREAT`` and
    never creates the parent directory, so probing cannot bring into existence the
    thing it is asking about. A missing file means nobody has ever taken it, which
    means free. Never raises.
    """
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX unsupported
        return None
    try:
        fd = os.open(str(lock_path), os.O_RDONLY)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            return _read_holder(lock_path)
        # We got it, so nobody held it. Drop it again immediately — a probe that
        # keeps the lock is not a probe.
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def probe(project_db_path: Path | str) -> LeaseHolder | None:
    """Who owns this project database right now, or ``None``.

    Checks the handoff claim first: a project mid-launch has no owner yet but is
    emphatically not free, and reporting it as free is how a reader steals a file
    from a worker that is three milliseconds from opening it.

    Never opens DuckDB, never creates anything, never raises — safe to call from a
    startup sweep or an offline maintenance script.
    """
    db = Path(project_db_path)
    return probe_path(handoff_claim_path(db)) or probe_path(owner_lease_path(db))


def owned_elsewhere(project_db_path: Path | str) -> bool:
    """Whether someone other than this API process owns the project's database.

    ``probe`` also reports the handle this process opened for a page read, which a
    launch closes. A handoff claim is always someone else's: it carries this
    process's pid while the worker holds it.
    """
    db = Path(project_db_path)
    if probe_path(handoff_claim_path(db)) is not None:
        return True
    holder = probe_path(owner_lease_path(db))
    return holder is not None and (holder.role, holder.pid) != ("api", os.getpid())
