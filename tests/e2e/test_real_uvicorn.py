"""One end-to-end test against a REAL uvicorn process (not ASGITransport).

The incident was an event loop wedged by synchronous DuckDB. This drives the
actual server over a TCP socket and proves, while the process-wide DuckDB lock is
held by another thread AND the gate's single execution slot is occupied by a hung
DB request (the real "an apply owns the DB" condition):

- ``/api/v1/health`` (liveness) stays 200 — the loop is not blocked;
- ``/api/v1/ready`` (readiness) returns 503 — it can't get the execution slot
  within its short admission deadline (bounded, not a hang), then recovers to 200
  once the slot frees;
- the server shuts down gracefully.

``ASGITransport`` runs the app on the test's own loop; this instead runs uvicorn
on its own loop in a background thread, so the socket + server machinery is real.
The gate object is shared in-process, so the test reads ``gate.snapshot`` to
coordinate deterministically (no sleep races).
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from ghsci.api import create_app
from ghsci.storage.duckdb.transactions import _GLOBAL_LOCK
from tests._support.duckdb_backend import duckdb_backend

pytestmark = [pytest.mark.e2e]

_BOUND = 15.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_real_server_liveness_and_readiness_under_locked_db(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        # execution=1: this test occupies the single slot to prove readiness bounding.
        app = create_app(backend, db_max_concurrent_execution=1)
        gate = app.state.db_gate
        port = _free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        t0 = time.monotonic()
        while not server.started:
            if time.monotonic() - t0 > _BOUND:
                raise AssertionError("uvicorn did not start")
            time.sleep(0.02)

        base = f"http://127.0.0.1:{port}"
        hung_started = threading.Event()
        try:
            with httpx.Client(base_url=base, timeout=_BOUND) as client:
                # Baseline: both green.
                assert client.get("/api/v1/health").status_code == 200
                assert client.get("/api/v1/ready").status_code == 200

                # Hold the process-wide DuckDB lock, then fire a DB request that
                # grabs the gate's single execution slot and blocks on the lock —
                # the real "a run owns the DB" condition.
                with _GLOBAL_LOCK:

                    def _fire_hung_db_request() -> None:
                        hung_started.set()
                        with httpx.Client(base_url=base, timeout=_BOUND) as c2:
                            c2.get("/api/v1/projects")  # blocks until lock released

                    th = threading.Thread(target=_fire_hung_db_request, daemon=True)
                    th.start()
                    hung_started.wait(_BOUND)
                    # Wait until that request actually occupies the execution slot.
                    t1 = time.monotonic()
                    while gate.snapshot["in_gate"] < 1:
                        if time.monotonic() - t1 > _BOUND:
                            raise AssertionError("hung DB request never occupied gate")
                        time.sleep(0.02)

                    # Liveness is dependency-free → still prompt (loop not wedged).
                    r = client.get("/api/v1/health", timeout=3.0)
                    assert r.status_code == 200
                    assert r.json()["status"] == "ok"
                    # Readiness can't acquire the busy slot within its deadline →
                    # bounded 503 (NOT a hang).
                    assert client.get("/api/v1/ready").status_code == 503

                # Lock released → the hung request drains and frees the slot.
                th.join(_BOUND)
                assert not th.is_alive()
                ok = False
                for _ in range(50):
                    if client.get("/api/v1/ready").status_code == 200:
                        ok = True
                        break
                    time.sleep(0.1)
                assert ok, "readiness did not recover after the lock was released"
        finally:
            server.should_exit = True
            thread.join(timeout=_BOUND)
            assert not thread.is_alive(), "uvicorn did not shut down gracefully"
