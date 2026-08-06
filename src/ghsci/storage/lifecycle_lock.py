"""Cross-process advisory lifecycle lock, co-located with the global DB file.

The lock coordinates every GHSCI process that touches persistent storage so the
**offline** physical-reset command (``scripts/reset_data.py``) can prove exclusive
ownership before deleting files:

- the API process holds a **shared** (``LOCK_SH``) lock for its whole lifespan —
  acquired *before* opening DuckDB, released *after* closing every connection.
  (Apply workers do **not**: ``storage/duckdb/worker_storage.py`` deliberately opens
  only the project DB and never constructs ``DuckdbBackend``, which is the sole
  acquirer. Per-project ownership is a different lock — see ``storage/project_lease``.)
- the offline reset acquires a **non-blocking exclusive** (``LOCK_EX``) lock before
  any inspection or deletion; if it can't, an API is still running and the reset
  aborts before touching a single file. Because workers hold no lifecycle lock, the
  reset also probes per-project leases to see them.

The lock lives at ``<global_db_path>.ghsci-lifecycle.lock`` (appended to the *whole*
filename, not suffix-replaced) so configurations that share an explicit
``global_db_path`` but differ in ``data_dir`` still coordinate. The file is pure
coordination metadata and is deliberately **not** removed by physical reset.

POSIX ``fcntl.flock`` only (Linux deployment + macOS dev) — that is **flock(2)**,
not fcntl(2) byte-range record locks, and the difference is load-bearing wherever
this class is used. An ``flock`` belongs to the *open file description*: a second
acquire conflicts even within one process, a descriptor shared with a child (via
``pass_fds``) keeps the lock alive for both, and the kernel releases it when the
last holder dies. fcntl record locks would instead self-succeed on a second
acquire and drop on *any* close — silently removing the protection.

The descriptor must therefore stay open for the lock to hold. ``release`` unlocks
and closes; ``detach`` closes without unlocking, for the one case where a child
process has inherited the descriptor and must keep the lock. Both are idempotent.

Per-project database ownership is a *different* lock built on the same mechanics —
see ``ghsci.storage.project_lease``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import TracebackType

try:  # POSIX only — Windows has no fcntl.flock. Fail clearly at acquire time.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX is unsupported for GHSCI
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "LifecycleLock",
    "LifecycleLockError",
    "lifecycle_lock_path",
    "read_holder_metadata",
]

_SUFFIX = ".ghsci-lifecycle.lock"


def read_holder_metadata(lock_path: Path) -> str | None:
    """Read a lock file's holder line **without locking it**.

    Diagnostic only, and deliberately unsynchronised: the point is to describe a
    lock somebody else is holding, which is exactly when you cannot take it. The
    read can therefore observe a torn or empty write, so every caller must treat
    the result as a hint and none may gate a decision on it. Never raises.
    """
    try:
        text = lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


class LifecycleLockError(RuntimeError):
    """The requested lifecycle lock could not be acquired (another GHSCI process
    holds a conflicting lock), or the platform does not support advisory locks."""


def lifecycle_lock_path(global_db_path: Path | str) -> Path:
    """The lock path for a global DB — appended to the complete filename so
    ``…/global.duckdb`` → ``…/global.duckdb.ghsci-lifecycle.lock`` (the ``.duckdb``
    suffix is preserved, not replaced)."""
    return Path(f"{global_db_path}{_SUFFIX}")


class LifecycleLock:
    """A held advisory lock on the lifecycle lock file.

    Acquire ``shared`` (many holders) or ``exclusive`` (sole holder); ``release`` is
    idempotent. Usable as a context manager for the offline command's exclusive hold.
    """

    def __init__(self, lock_path: Path) -> None:
        self._lock_path = lock_path
        self._fd: int | None = None

    @classmethod
    def for_global_db(cls, global_db_path: Path | str) -> LifecycleLock:
        return cls(lifecycle_lock_path(global_db_path))

    def _acquire(self, operation: int, *, mode: str) -> None:
        if fcntl is None:  # pragma: no cover - non-POSIX unsupported
            raise LifecycleLockError(
                "advisory lifecycle locks require POSIX fcntl.flock; "
                f"platform {sys.platform!r} is unsupported"
            )
        if self._fd is not None:
            return  # already holding — idempotent
        # The lock file is coordination metadata; create it if absent (its parent is
        # the global DB dir, which the caller is about to open/create anyway). Own the
        # descriptor outright (os.open) so the lock's lifetime is exactly ours.
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._lock_path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, operation | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            os.close(fd)
            raise LifecycleLockError(
                f"could not take {mode} lifecycle lock on {self._lock_path}: "
                f"held by another GHSCI process"
                + (
                    "; stop the API and all workers first"
                    if mode == "exclusive"
                    else ""
                )
            ) from exc
        self._fd = fd

    def acquire_shared(self) -> None:
        """Non-blocking shared lock. Many API/worker processes may hold it at once;
        fails only if an exclusive lock is held (an offline reset is mid-flight)."""
        assert fcntl is not None
        self._acquire(fcntl.LOCK_SH, mode="shared")

    def acquire_exclusive(self) -> None:
        """Non-blocking exclusive lock. Fails if ANY shared or exclusive lock is
        held — i.e. any API process or worker is still running."""
        assert fcntl is not None
        self._acquire(fcntl.LOCK_EX, mode="exclusive")

    @property
    def fd(self) -> int | None:
        """The held descriptor, for handing to a child via ``subprocess`` ``pass_fds``.
        ``None`` when not holding."""
        return self._fd

    def write_holder_metadata(self, text: str) -> None:
        """Stamp who we are into the locked file, for :func:`read_holder_metadata`.

        Best-effort and never raises: this is diagnostics, and failing to describe a
        lock must never fail the operation that holds it. No-op when not holding —
        writing to a file we have not locked would race a real holder's line.
        """
        fd = self._fd
        if fd is None:
            return
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, text.encode("utf-8"))
            os.fsync(fd)
        except OSError:
            pass

    def release(self) -> None:
        """Release the lock + close the descriptor. Idempotent; never raises.

        ``LOCK_UN`` first — see :meth:`detach` for why that matters once the
        descriptor has been shared with a child process.
        """
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def detach(self) -> None:
        """Close our descriptor **without unlocking**, leaving the lock held.

        The one correct teardown after the descriptor has been inherited by a child
        (``pass_fds``). A ``flock`` belongs to the *open file description*, which
        parent and child now share: closing one of the two descriptors leaves the
        lock held by the survivor, but ``LOCK_UN`` on either releases it for **both**.

        So calling :meth:`release` here would silently hand the resource to whoever
        asks next while the child is still using it — the exact race the lock exists
        to prevent, and invisible until it corrupts something. Idempotent; never raises.
        """
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            os.close(fd)
        except OSError:
            pass

    def __enter__(self) -> LifecycleLock:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
