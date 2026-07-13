"""End-to-end proof of the incident fix: the event loop stays responsive while the
process-serialized DuckDB execution slot is occupied.

Occupies the gate's single execution slot with a blocker running on a worker thread,
then asserts (via an ASGI transport, so real request handling runs) that ``/health``
answers promptly while a DB-backed route is admission-bounded to a ``503`` rather than
wedging the loop. Pre-fix, the DB route ran synchronous DuckDB on the loop and this
``/health`` request would hang.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

_BOUND = 5.0


async def _wait_event(ev: threading.Event) -> None:
    await asyncio.get_running_loop().run_in_executor(None, ev.wait, _BOUND)


async def test_health_responds_while_db_gate_is_occupied(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        # Short admission deadline so the blocked DB route resolves to 503 quickly.
        app = create_app(backend, db_admission_timeout_s=0.5)
        gate = app.state.db_gate

        started = threading.Event()
        release = threading.Event()

        def blocker() -> None:
            started.set()
            release.wait(_BOUND)

        blk = asyncio.create_task(gate.run(blocker, label="test-blocker"))
        await _wait_event(started)  # the single execution slot is now held

        transport = ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://t"
            ) as client:
                # Liveness answers promptly — the loop is NOT blocked by the occupied
                # gate (the blocker runs on a worker thread).
                r = await asyncio.wait_for(client.get("/api/v1/health"), timeout=2.0)
                assert r.status_code == 200
                assert r.json()["status"] == "ok"

                # A DB-backed route is admission-bounded: it can't get the execution
                # slot within the deadline → 503, not an unbounded hang.
                r2 = await asyncio.wait_for(client.get("/api/v1/projects"), timeout=3.0)
                assert r2.status_code == 503
        finally:
            release.set()
            await blk

        # Slot released → the gate serves normally again.
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t"
        ) as client:
            r3 = await client.get("/api/v1/projects")
            assert r3.status_code == 200
