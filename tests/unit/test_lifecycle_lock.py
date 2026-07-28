"""Cross-process advisory lifecycle lock (``ghsci.storage.lifecycle_lock``).

Proves the coordination contract the offline physical reset relies on: many holders
may share the lock, an exclusive request is refused while any shared lock is held,
release is idempotent, and the lock file is co-located with the global DB (suffix
appended, not replaced). ``flock`` conflicts are per open-file-description, so two
``LifecycleLock`` instances in one process model two processes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.storage.lifecycle_lock import (
    LifecycleLock,
    LifecycleLockError,
    lifecycle_lock_path,
)


def test_lock_path_appends_suffix_without_replacing_duckdb() -> None:
    assert (
        lifecycle_lock_path(Path("/srv/data/global.duckdb")).name
        == "global.duckdb.ghsci-lifecycle.lock"
    )


def test_shared_locks_coexist_but_block_exclusive(tmp_path: Path) -> None:
    gdb = tmp_path / "global.duckdb"
    a = LifecycleLock.for_global_db(gdb)
    b = LifecycleLock.for_global_db(gdb)
    a.acquire_shared()
    b.acquire_shared()  # a second shared holder is fine

    exclusive = LifecycleLock.for_global_db(gdb)
    with pytest.raises(LifecycleLockError):
        exclusive.acquire_exclusive()  # refused while shared locks are held

    a.release()
    b.release()
    exclusive.acquire_exclusive()  # now free
    exclusive.release()


def test_exclusive_blocks_new_shared(tmp_path: Path) -> None:
    gdb = tmp_path / "global.duckdb"
    ex = LifecycleLock.for_global_db(gdb)
    ex.acquire_exclusive()
    with pytest.raises(LifecycleLockError):
        LifecycleLock.for_global_db(gdb).acquire_shared()
    ex.release()


def test_release_is_idempotent(tmp_path: Path) -> None:
    lock = LifecycleLock.for_global_db(tmp_path / "global.duckdb")
    lock.acquire_shared()
    lock.release()
    lock.release()  # must not raise


def test_context_manager_releases(tmp_path: Path) -> None:
    gdb = tmp_path / "global.duckdb"
    with LifecycleLock.for_global_db(gdb) as lock:
        lock.acquire_exclusive()
    # released on exit → a fresh exclusive lock succeeds
    again = LifecycleLock.for_global_db(gdb)
    again.acquire_exclusive()
    again.release()
