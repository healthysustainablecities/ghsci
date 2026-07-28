"""Cross-process advisory lifecycle lock, co-located with the global DB file.

The lock coordinates every GHSCI process that touches persistent storage so the
**offline** physical-reset command (``scripts/reset_data.py``) can prove exclusive
ownership before deleting files:

- the API process and every apply/analysis worker hold a **shared** (``LOCK_SH``)
  lock for their whole lifespan — acquired *before* opening DuckDB, released *after*
  closing every connection;
- the offline reset acquires a **non-blocking exclusive** (``LOCK_EX``) lock before
  any inspection or deletion; if it can't, an API or worker is still running and the
  reset aborts before touching a single file.

The lock lives at ``<global_db_path>.ghsci-lifecycle.lock`` (appended to the *whole*
filename, not suffix-replaced) so configurations that share an explicit
``global_db_path`` but differ in ``data_dir`` still coordinate. The file is pure
coordination metadata and is deliberately **not** removed by physical reset.

POSIX ``fcntl.flock`` only (Linux deployment + macOS dev). ``flock`` locks are keyed
to the open file description, so the descriptor must stay open for the lock to hold;
``release`` closes it and is idempotent.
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

__all__ = ["LifecycleLock", "LifecycleLockError", "lifecycle_lock_path"]

_SUFFIX = ".ghsci-lifecycle.lock"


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

    def release(self) -> None:
        """Release the lock + close the descriptor. Idempotent; never raises."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)  # type: ignore[union-attr]
        except OSError:
            pass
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
