"""The recorder stops lying: executemany counts, pool wait is measured.

Before this, `_RecordingCursor` overrode `execute` only (task bulk inserts
through `executemany` were invisible), the pool-checkout wait was hardcoded
zero, and nothing surfaced psycopg_pool's own counters.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.performance import (  # noqa: E402
    TaskPerformanceRecorder,
    bind_task_performance,
)
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_tel_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def test_executemany_statements_are_recorded(backend: Any) -> None:
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        with backend._connections.connection() as conn:  # noqa: SLF001
            conn.cursor().executemany("SELECT %s::int", [(1,), (2,), (3,)])
    metrics = recorder.snapshot()
    assert metrics.db_statement_count >= 1
    assert metrics.db_execute_seconds > 0


def test_pool_checkout_wait_is_attributed(backend: Any) -> None:
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        with backend._connections.connection() as conn:  # noqa: SLF001
            conn.execute("SELECT 1")
    metrics = recorder.snapshot()
    # A free pool waits microseconds, not zero-by-construction.
    assert metrics.db_wait_seconds > 0


def test_pool_stats_reports_the_true_ceiling(backend: Any) -> None:
    stats = backend._connections.pool_stats()  # noqa: SLF001
    assert stats["ceiling"] == stats["pool_max"] + 1
    assert "pool_size" in stats


def test_the_health_probe_is_not_a_statement(backend: Any) -> None:
    """check=check_connection probes with execute('') at checkout; the
    recorder must not count it."""
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        with backend._connections.connection() as conn:  # noqa: SLF001
            conn.execute("SELECT %s::text", (str(uuid4()),))
    metrics = recorder.snapshot()
    assert metrics.db_statement_count == 1
