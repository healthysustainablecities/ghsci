"""`make dev` reloads on a change, but not while the server is executing a run.

A `git pull` into the checkout is a change, and a restart under a run ends it
`failed`. What must hold: a reload waits for the two counts the deploy drain
reads, keeps every change it waited on, and never waits on a server that is not
there, or a file that broke the last start could never be fixed.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from scripts import dev_api

pytestmark = pytest.mark.unit

_HOST = "127.0.0.1"


@pytest.fixture
def admission() -> Iterator[tuple[int, dict[str, Any]]]:
    """A server answering the admission probe with the returned, mutable body."""
    body: dict[str, Any] = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.path == "/api/v1/system/admission"
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer((_HOST, 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port, body
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    ("executing", "leases", "busy"),
    [(0, 0, False), (1, 0, True), (0, 1, True), (2, 3, True)],
)
def test_busy_is_what_the_deploy_drain_waits_on(
    admission: tuple[int, dict[str, Any]], executing: int, leases: int, busy: bool
) -> None:
    port, body = admission
    body.update(executing=executing, shared_lease_count=leases)
    assert dev_api.is_busy(_HOST, port) is busy


def test_a_server_that_is_not_there_is_not_busy() -> None:
    with socket.socket() as probe:
        probe.bind((_HOST, 0))
        port = probe.getsockname()[1]
    assert dev_api.is_busy(_HOST, port) is False


def test_a_server_too_slow_to_answer_counts_as_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev_api, "_PROBE_TIMEOUT_S", 0.05)
    with socket.socket() as silent:  # Listens, and never answers.
        silent.bind((_HOST, 0))
        silent.listen()
        assert dev_api.is_busy(_HOST, silent.getsockname()[1]) is True


def _reloader(
    monkeypatch: pytest.MonkeyPatch,
    changes: list[list[Path] | None],
    busy: list[bool],
    server_alive: bool = True,
) -> tuple[Any, list[bool]]:
    """A reloader with no process or file watcher behind it: ``changes`` is what
    each poll of the watcher finds, ``busy`` what each probe answers."""
    answers = iter(changes)
    monkeypatch.setattr(
        dev_api.ChangeReload, "should_restart", lambda _self: next(answers)
    )
    monkeypatch.setattr(dev_api, "is_busy", lambda _host, _port: busy.pop(0))
    reloader = object.__new__(dev_api.DrainingReload)
    reloader._held = set()  # noqa: SLF001
    reloader.config = type("_Config", (), {"host": _HOST, "port": 8000})
    reloader.process = type("_Process", (), {"is_alive": lambda _: server_alive})()
    return reloader, busy


def test_a_change_during_a_run_reloads_when_the_run_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = Path("a.py"), Path("b.py")
    reloader, _ = _reloader(
        monkeypatch,
        changes=[[first], None, [second], None],
        busy=[True, True, True, False],
    )
    assert reloader.should_restart() is None
    assert reloader.should_restart() is None
    assert reloader.should_restart() is None
    # Everything that changed while it waited, once.
    assert reloader.should_restart() == [first, second]


def test_a_reload_on_an_idle_server_is_not_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed = Path("a.py")
    reloader, _ = _reloader(monkeypatch, changes=[[changed]], busy=[False])
    assert reloader.should_restart() == [changed]


def test_a_server_that_died_reloads_on_the_fix_without_being_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file that broke the last start leaves no server, but the reloader holds
    the listening socket, so a probe would time out and read as busy, and the fix
    would wait for ever. Found on the real process."""
    fixed = Path("a.py")
    reloader, busy = _reloader(
        monkeypatch, changes=[[fixed]], busy=[True], server_alive=False
    )
    assert reloader.should_restart() == [fixed]
    assert busy == [True]


def test_a_poll_with_nothing_changed_does_not_probe_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reloader, busy = _reloader(monkeypatch, changes=[None, []], busy=[True])
    assert reloader.should_restart() is None
    assert reloader.should_restart() is None
    assert busy == [True]
