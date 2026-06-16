"""Tier 2 — the apply worker self-terminates when its parent (the API) dies.

The worker holds the per-project DuckDB write lock; as a subprocess child it
outlives a parent killed without the lifespan cleanup (``kill -9`` / ``--reload``
restart / crash), so it watches a parent-held **liveness pipe** and exits the
instant that pipe hits EOF (the parent's write end closed). These cover the
watchdog's branches in isolation with a real pipe; the real-subprocess behaviour is
in ``tests/e2e/test_worker_orphan_self_exit``.
"""

from __future__ import annotations

import os

import pytest

import ghsci.orchestration.worker as worker


def _raising_exit(captured: dict[str, int]):
    def _exit(code: int) -> None:
        captured["code"] = code
        raise SystemExit(code)  # break out of the watchdog loop in the test harness

    return _exit


@pytest.mark.unit
def test_watchdog_exits_on_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    # Closing the write end ⇒ the read end sees EOF ⇒ os._exit(_EXIT_ORPHANED).
    read_fd, write_fd = os.pipe()
    captured: dict[str, int] = {}
    monkeypatch.setattr(worker.os, "_exit", _raising_exit(captured))
    os.close(write_fd)  # parent "dies" → EOF on read_fd
    try:
        with pytest.raises(SystemExit):
            worker._watch_liveness_and_exit(read_fd)
    finally:
        os.close(read_fd)
    assert captured["code"] == worker._EXIT_ORPHANED


@pytest.mark.unit
def test_watchdog_ignores_a_written_byte_then_exits_on_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A byte on the pipe is a no-op (the loop continues); EOF after it still exits.
    read_fd, write_fd = os.pipe()
    monkeypatch.setattr(worker.os, "_exit", _raising_exit({}))
    os.write(write_fd, b"x")
    os.close(write_fd)
    try:
        with pytest.raises(SystemExit):
            worker._watch_liveness_and_exit(read_fd)
    finally:
        os.close(read_fd)


@pytest.mark.unit
def test_watchdog_exits_on_read_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # A broken pipe (OSError) is treated like EOF ⇒ exit.
    captured: dict[str, int] = {}
    monkeypatch.setattr(worker.os, "_exit", _raising_exit(captured))

    def boom(_fd: int, _n: int) -> bytes:
        raise OSError("broken pipe")

    monkeypatch.setattr(worker.os, "read", boom)
    with pytest.raises(SystemExit):
        worker._watch_liveness_and_exit(123)
    assert captured["code"] == worker._EXIT_ORPHANED


@pytest.mark.unit
def test_install_is_noop_without_liveness_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # No env var (direct/test invocation) ⇒ no watchdog thread.
    monkeypatch.delenv(worker._LIVENESS_FD_ENV, raising=False)

    def boom(**_kw: object) -> object:
        raise AssertionError("watchdog thread must not start without the liveness fd")

    monkeypatch.setattr(worker.threading, "Thread", boom)
    worker._install_parent_death_watch()  # no raise ⇒ no thread started


@pytest.mark.unit
def test_install_starts_watchdog_reading_the_env_fd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(worker._LIVENESS_FD_ENV, "7")
    captured: dict[str, object] = {}

    class _FakeThread:
        def __init__(self, **kw: object) -> None:
            captured.update(kw)

        def start(self) -> None:
            captured["started"] = True

    monkeypatch.setattr(worker.threading, "Thread", _FakeThread)
    worker._install_parent_death_watch()

    assert captured["started"] is True
    assert captured["target"] is worker._watch_liveness_and_exit
    assert captured["args"] == (7,)
    assert captured["daemon"] is True
