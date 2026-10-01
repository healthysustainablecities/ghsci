"""A cancel reaches the statement that is running.

A run's cancel flag is polled between tasks. A cancel that cannot interrupt the
statement in flight therefore waits for it, however long it takes: a London
re-run sat in `cancelling` behind one query for over an hour (2026-10-01).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from tests._support.backends import open_backend, open_project

# Each runs for minutes unless interrupted.
_SLOW = {
    "postgres": "SELECT pg_sleep(300)",
    "duckdb": "SELECT count(*) FROM range(100000000) a, range(10000) b "
    "WHERE a.range * b.range = -1",
}


def _execute(backend: Any, backend_kind: str, statement: str) -> None:
    if backend_kind == "postgres":
        with backend._connections.connection() as conn:
            conn.execute(statement)
    else:
        backend._con.execute(statement)


def test_interrupt_stops_the_running_statement(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path / "interrupt") as b:
        backend = open_project(b).backend
        raised: list[BaseException] = []

        def run() -> None:
            try:
                _execute(backend, backend_kind, _SLOW[backend_kind])
            except Exception as exc:  # noqa: BLE001 - the assertion reads it
                raised.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 30
        # Repeat until it lands: the statement may not have started yet, and an
        # interrupt with nothing running is a no-op.
        while thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.5)
            backend.interrupt_running_statements()
            thread.join(timeout=0.5)

        assert not thread.is_alive(), "the statement outlived its interrupt"
        assert raised, "the statement finished instead of being interrupted"
