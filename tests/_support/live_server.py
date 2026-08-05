"""Run an ASGI app on a REAL uvicorn server, over a real socket.

``TestClient`` / ``ASGITransport`` run the app on the caller's own event loop,
which is exactly wrong for two jobs: proving the loop is not wedged by
synchronous DuckDB (``tests/e2e/test_real_uvicorn.py``), and measuring a long
pipeline run without the harness perturbing what it measures (the release
sweep). Both want uvicorn on its own loop in a background thread.

The port is chosen by the OS rather than fixed, so concurrent test sessions
cannot collide.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import uvicorn

DEFAULT_BOUND_S = 15.0
"""Deadline for both startup and shutdown. Generous for a local bind, but a
bound rather than a hang: a server that never comes up fails the caller instead
of blocking it forever."""


def free_port() -> int:
    """An OS-assigned free port. Racy in principle — the socket closes before
    uvicorn binds — but the window is microseconds and the alternative is a
    fixed port that collides between parallel sessions."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def live_server(
    app: Any,
    *,
    timeout_s: float = DEFAULT_BOUND_S,
    client_timeout_s: float | None = None,
) -> Iterator[httpx.Client]:
    """Serve ``app`` on a background uvicorn thread; yield a client bound to it.

    ``client_timeout_s`` defaults to ``timeout_s``. Pass a larger value when
    individual requests may legitimately outlast the startup bound — the sweep's
    workflow polls are short, but its callers set their own deadlines.

    Shutdown is asserted, not merely requested: a server that will not exit
    leaks a thread into every subsequent test in the session, and the resulting
    failure appears somewhere unrelated.
    """
    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + timeout_s
    while not server.started:
        if time.monotonic() > deadline:
            server.should_exit = True
            thread.join(timeout=timeout_s)
            raise AssertionError(f"uvicorn did not start within {timeout_s}s")
        time.sleep(0.02)

    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            timeout=client_timeout_s if client_timeout_s is not None else timeout_s,
        ) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(timeout=timeout_s)
        assert not thread.is_alive(), "uvicorn did not shut down gracefully"
