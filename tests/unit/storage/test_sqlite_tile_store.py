"""Tier 2 — the SQLite map tile store (``ghsci.storage.sqlite.tile_cache``).

The store replaced cachelib's one-file-per-entry cache for ``map_tiles``,
whose prune listed and opened every entry on each write once the cache was
full — on the event loop. What it has to keep: a tile reads back byte for
byte, the entry cap and the byte budget hold with least-recently-used
eviction, two processes can write to one database, a read never waits for a
writer, and a broken database is a miss rather than an error.

Opens the database directly where the claim is about the database itself (a
second process's lock, the counters agreeing with the rows), hence ``TID251``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from ghsci.storage.sqlite.tile_cache import SqliteTileStore, TileStoreUsage
from tests._support.tile_store_writer import MAX_BYTES, MAX_ENTRIES, tile_bytes

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _store(path: Path, **overrides: Any) -> SqliteTileStore:
    options: dict[str, Any] = {"max_entries": 8, "max_bytes": 1 << 20, "ttl_s": 3600}
    options.update(overrides)
    return SqliteTileStore(path, **options)


def test_a_tile_reads_back_byte_for_byte(tmp_path: Path) -> None:
    """An empty tile (a 204, stored as ``b""``) must come back as ``b""``, not
    ``None``: the route tells a cached empty tile from a miss by its type."""
    path = tmp_path / "tiles.sqlite"
    store = _store(path)
    tiles = {"empty": b"", "small": bytes(range(256)) * 4, "large": os.urandom(300_000)}
    for key, value in tiles.items():
        assert store.set(key, value) is True

    for key, value in tiles.items():
        served = store.get(key)
        assert type(served) is bytes
        assert served == value
    store.close()

    # Another store over the same file — another API process — reads them too.
    reopened = _store(path)
    assert reopened.get("large") == tiles["large"]
    assert reopened.get("absent") is None
    reopened.close()


def test_an_expired_tile_is_a_miss(tmp_path: Path) -> None:
    clock = _Clock()
    store = _store(tmp_path / "tiles.sqlite", ttl_s=60, clock=clock)
    store.set("default", b"a")
    store.set("short", b"b", timeout=5)
    store.set("forever", b"c", timeout=0)  # cachelib's 0: never expires

    clock.now += 30
    assert store.get("short") is None
    assert store.get("default") == b"a"
    clock.now += 31
    assert store.get("default") is None
    clock.now += 10 * 365 * 86_400
    assert store.get("forever") == b"c"


def test_the_entry_cap_evicts_the_least_recently_used_tile(tmp_path: Path) -> None:
    """A read counts as a use: the tile written first but read since outlives
    one written later and never read."""
    clock = _Clock()
    store = _store(tmp_path / "tiles.sqlite", max_entries=3, clock=clock)
    for key in ("a", "b", "c"):
        store.set(key, key.encode())
        clock.now += 60
    assert store.get("a") == b"a"
    clock.now += 60

    store.set("d", b"d")

    assert store.get("b") is None
    assert [store.get(key) for key in ("a", "c", "d")] == [b"a", b"c", b"d"]
    usage = store.usage()
    assert usage is not None
    assert usage.entries == 3


def test_the_byte_budget_evicts_until_the_tiles_fit(tmp_path: Path) -> None:
    clock = _Clock()
    store = _store(
        tmp_path / "tiles.sqlite", max_entries=100, max_bytes=10_000, clock=clock
    )
    for i in range(5):
        assert store.set(f"t{i}", bytes([i]) * 3_000)
        clock.now += 1
        usage = store.usage()
        assert usage is not None
        assert usage.bytes <= 10_000

    # Three 3,000-byte tiles fit in 10,000; the two oldest went.
    assert store.get("t0") is None and store.get("t1") is None
    assert store.get("t4") == bytes([4]) * 3_000

    # A tile bigger than the whole budget is refused, and evicts nothing.
    assert store.set("huge", b"x" * 10_001) is False
    assert store.usage() == usage
    assert store.get("t2") is not None


def test_two_processes_share_one_store(tmp_path: Path) -> None:
    """Two API processes over one cache directory: each write and its eviction
    is one transaction, so the writers never fail, never overshoot the bounds,
    and leave counters that agree with the rows."""
    path = tmp_path / "tiles.sqlite"
    sync = tmp_path / "sync"
    sync.mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(REPO_ROOT / "src"), str(REPO_ROOT)]),
    }
    writers = [
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "tests._support.tile_store_writer",
                str(path),
                name,
                "400",
                str(sync),
            ],
            cwd=tmp_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name in ("one", "two")
    ]
    deadline = time.monotonic() + 60
    while not all((sync / f"{n}.ready").exists() for n in ("one", "two")):
        for writer in writers:
            if writer.poll() is not None:
                pytest.fail(writer.communicate()[1])
        assert time.monotonic() < deadline
        time.sleep(0.01)
    (sync / "go").touch()
    for writer in writers:
        out, err = writer.communicate(timeout=120)
        assert writer.returncode == 0, err
        assert json.loads(out) == {"refused": 0}

    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = con.execute("SELECT key, value, size FROM tiles").fetchall()
        counted = con.execute("SELECT entries, bytes FROM tile_cache_usage").fetchone()
    finally:
        con.close()
    assert counted == (len(rows), sum(size for _, _, size in rows))
    assert 0 < len(rows) <= MAX_ENTRIES
    assert counted[1] <= MAX_BYTES
    for key, value, size in rows:
        assert value == tile_bytes(key)
        assert size == len(value)


def test_a_read_never_waits_for_a_writer(tmp_path: Path) -> None:
    """Another process holds the write lock in the middle of an eviction. A
    read is answered from the last committed state at once — with a read
    timeout of 5 s it would take 5 s if it queued behind the writer — and a
    write gives up at its own short timeout instead of raising."""
    path = tmp_path / "tiles.sqlite"
    store = _store(path, read_timeout_s=5.0, write_timeout_s=0.05)
    store.set("kept", b"tile")

    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    other.execute("DELETE FROM tiles")
    try:
        started = time.monotonic()
        assert store.get("kept") == b"tile"
        assert time.monotonic() - started < 2.5

        assert store.set("new", b"tile") is False
    finally:
        other.execute("ROLLBACK")
        other.close()

    assert store.set("new", b"tile") is True
    assert store.get("new") == b"tile"


def test_a_read_does_not_take_the_write_lock(tmp_path: Path) -> None:
    """This process's writes, and the evictions inside them, are serialized by
    one lock; a read must not need it, or every hit would queue behind every
    eviction."""
    store = _store(tmp_path / "tiles.sqlite")
    store.set("k", b"tile")
    served: list[bytes | None] = []

    with store._write_lock:  # noqa: SLF001 — a write is in progress
        reader = threading.Thread(target=lambda: served.append(store.get("k")))
        reader.start()
        reader.join(timeout=5)
        assert not reader.is_alive()
    assert served == [b"tile"]


def test_a_corrupt_database_is_a_miss_not_an_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "tiles.sqlite"
    path.write_bytes(b"this is not a database " * 1_000)

    with caplog.at_level(logging.WARNING, logger="ghsci.storage.sqlite.tile_cache"):
        store = _store(path)
        for _ in range(20):
            assert store.get("k") is None
            assert store.set("k", b"tile") is False
    # Said, once — not once per tile while a map pans.
    assert len(caplog.records) == 1
    assert str(path) in caplog.records[0].getMessage()

    # The cache is disposable: deleting the file is the repair, and the store
    # picks up the new one without a restart.
    path.unlink()
    assert store.set("k", b"tile") is True
    assert store.get("k") == b"tile"


def test_a_deleted_file_is_let_go_and_made_again(tmp_path: Path) -> None:
    """Clear downloads empties the cache directory while the API runs. The
    store must not go on serving the deleted file from its open connections —
    and holding its space until a restart: it misses, and the next write
    starts a new file, which is what is on disk."""
    directory = tmp_path / "map_tiles"
    store = _store(directory / "tiles.sqlite")
    store.set("old", b"tile")
    assert store.get("old") == b"tile"

    shutil.rmtree(directory)

    assert store.get("old") is None
    assert store.set("new", b"tile") is True
    assert store.get("new") == b"tile"
    assert store.get("old") is None
    assert store.usage() == TileStoreUsage(entries=1, bytes=4)
    con = sqlite3.connect(directory / "tiles.sqlite")
    try:
        assert con.execute("SELECT key FROM tiles").fetchall() == [("new",)]
    finally:
        con.close()
    store.close()


def test_a_closed_store_misses(tmp_path: Path) -> None:
    store = _store(tmp_path / "tiles.sqlite")
    store.set("k", b"tile")
    store.close()
    assert store.get("k") is None
    assert store.set("k", b"tile") is False
    store.close()  # idempotent


def test_the_database_is_in_wal_mode(tmp_path: Path) -> None:
    """WAL is what lets readers run beside a writer; it is a property of the
    file, so check the file."""
    path = tmp_path / "tiles.sqlite"
    _store(path).close()
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    finally:
        con.close()
