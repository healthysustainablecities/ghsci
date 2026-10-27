"""One of several processes writing to one shared map tile store.

``tests/unit/storage/test_sqlite_tile_store.py`` starts two of these against
one database file, the way two API processes share one cache directory. Each
announces it is ready, waits for the others, then writes (and reads back)
tiles whose bytes are a function of their key, so the parent can check every
surviving row byte for byte. Some keys are shared between the writers, so the
two also race to replace the same row.

Usage: ``python -m tests._support.tile_store_writer <db> <name> <count> <sync dir>``
Prints one JSON object: how many writes the store refused.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

from ghsci.storage.sqlite.tile_cache import SqliteTileStore

MAX_ENTRIES = 48
MAX_BYTES = 512 * 1024


def tile_bytes(key: str) -> bytes:
    """1-40 KiB of bytes determined by ``key`` alone."""
    digest = hashlib.sha256(key.encode()).digest()
    return digest * (32 + int.from_bytes(digest[:2]) % 1248)


def tile_key(name: str, i: int) -> str:
    return f"shared-{i % 60}" if i % 3 == 0 else f"{name}-{i}"


def main(argv: list[str]) -> int:
    db, name, count, sync = Path(argv[0]), argv[1], int(argv[2]), Path(argv[3])
    store = SqliteTileStore(
        db,
        max_entries=MAX_ENTRIES,
        max_bytes=MAX_BYTES,
        ttl_s=3600,
        write_timeout_s=10.0,
    )
    (sync / f"{name}.ready").touch()
    deadline = time.monotonic() + 30
    while not (sync / "go").exists() and time.monotonic() < deadline:
        time.sleep(0.001)
    refused = 0
    for i in range(count):
        key = tile_key(name, i)
        if not store.set(key, tile_bytes(key)):
            refused += 1
        store.get(tile_key(name, i // 2))
    store.close()
    print(json.dumps({"refused": refused}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
