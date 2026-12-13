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
from tests._support.workflow_plane import make_control_plane

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

_BOUND = 5.0


async def _wait_event(ev: threading.Event) -> None:
    await asyncio.get_running_loop().run_in_executor(None, ev.wait, _BOUND)


async def test_health_responds_while_db_gate_is_occupied(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        # Short admission deadline so the blocked DB route resolves to 503 quickly.
        # execution=1: this test occupies the single slot to prove admission bounding.
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            db_admission_timeout_s=0.5,
            db_max_concurrent_execution=1,
        )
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


async def _await_snapshot(gate: object, key: str, value: int) -> None:
    """Wait until a gate snapshot counter reaches ``value`` (bounded)."""
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    while gate.snapshot[key] != value:  # type: ignore[attr-defined]
        if loop.time() - t0 > _BOUND:
            raise AssertionError(f"snapshot[{key}] never reached {value}")
        await asyncio.sleep(0.005)


async def test_saturation_rejects_excess_with_503_at_http(tmp_path: Path) -> None:
    """More concurrent DB requests than ``db_max_pending_requests`` → the excess
    get an immediate 503 (bounded admission), the admitted ones drain to 200 once
    the slot frees, and pending never exceeds the bound. Proven through the real
    ASGI stack, not just the gate unit.
    """
    with duckdb_backend(tmp_path) as backend:
        # 3 admission slots, single execution slot, generous deadline so admitted
        # requests WAIT (not time out) until the blocker releases the execution slot.
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            db_max_pending_requests=3,
            db_admission_timeout_s=_BOUND,
            db_max_concurrent_execution=1,
        )
        gate = app.state.db_gate

        started = threading.Event()
        release = threading.Event()

        def blocker() -> None:
            started.set()
            release.wait(_BOUND)

        blk = asyncio.create_task(gate.run(blocker, label="test-blocker"))
        await _wait_event(started)  # blocker holds 1 pending + the execution slot

        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t"
        ) as client:
            # 8 concurrent DB requests. 2 free pending slots (3 − blocker) → 2 get
            # admitted and wait on execution; the other 6 → immediate 503.
            reqs = [
                asyncio.create_task(client.get("/api/v1/projects")) for _ in range(8)
            ]
            # Wait until both free pending slots are taken AND every request has
            # been decided, before releasing. Full slots alone are not enough: on
            # a busy host a request can still be on its way to the gate, and if
            # it arrives after release.set() frees a slot it is admitted — the
            # nightly saw [200, 200, 200, 503 x5]. The six rejections complete at
            # once (the two admitted ones block on the execution slot), so six
            # finished tasks means all eight decisions are in.
            await _await_snapshot(gate, "available_pending", 0)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            while sum(task.done() for task in reqs) < 6:
                if loop.time() - t0 > _BOUND:
                    raise AssertionError("the excess requests were never rejected")
                await asyncio.sleep(0.005)

            # Loop still healthy under saturation.
            h = await asyncio.wait_for(client.get("/api/v1/health"), timeout=2.0)
            assert h.status_code == 200

            release.set()
            await blk
            responses = await asyncio.gather(*reqs)

        codes = sorted(r.status_code for r in responses)
        assert codes.count(503) == 6, codes  # excess rejected immediately
        assert codes.count(200) == 2, codes  # admitted drained to completion
        for r in responses:
            if r.status_code == 503:
                assert r.headers.get("Retry-After") == "1"
        # Fully drained: bound restored, nothing left in the gate.
        assert gate.snapshot["available_pending"] == 3
        assert gate.snapshot["in_gate"] == 0
