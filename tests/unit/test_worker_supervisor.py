"""Tier 2 — ``WorkerSupervisor`` map lifecycle (no real subprocesses).

``WorkerSupervisor`` owns the live apply-worker subprocesses keyed by run id. Its
``spawn`` callable is injectable, so these tests drive the track / forget /
cancel / shutdown map logic with a fake spawn + fake handles — no subprocess
machinery, no DuckDB.
"""

from __future__ import annotations

import threading
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.storage.ids import RunId


class _FakeHandle:
    def __init__(self, run_id: RunId, project_id: str | None = None) -> None:
        self.run_id = run_id
        self.project_id = project_id
        self.terminated = 0
        self.killed = 0
        self.stopped = 0
        self.terminal_status: str | None = None
        self.completed = threading.Event()

    def abandon(self) -> None:
        self.terminated += 1

    def stop(self) -> None:
        self.stopped += 1

    def kill(self) -> None:
        self.killed += 1
        self.completed.set()

    def wait(self, timeout: float | None = None) -> bool:
        return self.completed.wait(timeout)


class _FakeJob:
    def __init__(self, run_id: RunId, project_id: str = "p") -> None:
        self.run_id = run_id
        self.project_id = project_id


def _make() -> tuple[WorkerSupervisor, dict[str, Any]]:
    """A supervisor whose ``spawn`` returns fake handles; ``cap`` captures the
    last handle's ``on_done`` so a test can simulate the reader thread firing it."""
    cap: dict[str, Any] = {}

    def fake_spawn(
        job: Any,
        *,
        backend: Any,
        bus: Any,
        on_done: Any,
        timeout_s: float | None = None,
        inherit_fds: tuple[int, ...] = (),
    ) -> _FakeHandle:
        handle = _FakeHandle(job.run_id)
        cap["on_done"] = on_done
        cap["timeout_s"] = timeout_s
        return handle

    return WorkerSupervisor(spawn=fake_spawn), cap


@pytest.mark.unit
def test_spawn_passes_the_run_timeout_through() -> None:
    """The ceiling is set per spawn, so a caller with no deployment bound
    gets no ceiling rather than an arbitrary one."""
    sup, cap = _make()
    sup.spawn(_FakeJob(RunId(uuid4())), backend=None, bus=None, timeout_s=1800.0)
    assert cap["timeout_s"] == 1800.0

    sup.spawn(_FakeJob(RunId(uuid4())), backend=None, bus=None)
    assert cap["timeout_s"] is None


@pytest.mark.unit
def test_on_done_does_not_evict_a_respawned_run() -> None:
    """A fast re-spawn of the same run id must survive the OLD worker's terminal
    callback — the latent race the bare ``workers.pop(rid)`` had."""
    sup, cap = _make()
    rid = RunId(uuid4())
    old = sup.spawn(_FakeJob(rid), backend=None, bus=None)
    old_on_done = cap["on_done"]
    new = sup.spawn(_FakeJob(rid), backend=None, bus=None)  # re-spawn, same id
    old_on_done(old)  # old worker finishes late
    assert sup.get(rid) is new  # new worker NOT evicted by the old one's callback


@pytest.mark.unit
def test_spawn_does_not_track_a_worker_that_already_completed() -> None:
    """Completion-before-registration race: ``spawn_worker`` starts the reader
    thread before returning, so a fast worker can fire ``on_done`` (= ``_forget``)
    before ``spawn`` registers the handle. The handle is terminal by then and
    must NOT be left tracked — otherwise ``is_tracked`` stays True forever and
    project-DB readers see ``pipeline_running`` after the subprocess is gone."""
    cap: dict[str, Any] = {}

    def fast_spawn(
        job: Any,
        *,
        backend: Any,
        bus: Any,
        on_done: Any,
        timeout_s: float | None = None,
        inherit_fds: tuple[int, ...] = (),
    ) -> _FakeHandle:
        handle = _FakeHandle(job.run_id)
        handle.terminal_status = "completed"  # the reader sets it before on_done
        on_done(handle)  # reader thread fires the terminal callback BEFORE return
        cap["on_done"] = on_done
        return handle

    sup = WorkerSupervisor(spawn=fast_spawn)
    rid = RunId(uuid4())
    sup.spawn(_FakeJob(rid), backend=None, bus=None)
    assert sup.get(rid) is None
    assert sup.is_tracked(rid) is False


@pytest.mark.unit
def test_a_reserved_run_is_tracked_before_its_worker_exists() -> None:
    """The launcher releases the API's cached project handle before spawning.

    In that gap the project database belongs to nobody, and a read landing
    there re-opens it read-write in the API and caches it — which then makes
    the worker's own exclusive open fail and takes the ingest down. The
    reservation is what makes ``project_db_locked`` answer truthfully for the
    whole window rather than only once the handle is registered.
    """
    sup, _ = _make()
    rid = RunId(uuid4())

    assert sup.is_tracked(rid) is False
    with sup.reserve(rid):
        assert sup.is_tracked(rid) is True, "the launch window must read as locked"
        handle = sup.spawn(_FakeJob(rid), backend=None, bus=None)
    # Coverage is continuous: the registered handle takes over from the
    # reservation, so there is no instant where the run reads as unlocked.
    assert sup.is_tracked(rid) is True
    assert sup.get(rid) is handle


@pytest.mark.unit
def test_a_reservation_is_released_when_the_spawn_raises() -> None:
    """A failed launch must not leave the project permanently unreadable."""

    def broken_spawn(job: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no worker for you")

    sup = WorkerSupervisor(spawn=broken_spawn)
    rid = RunId(uuid4())

    with pytest.raises(RuntimeError, match="no worker"):  # noqa: SIM117
        with sup.reserve(rid):
            sup.spawn(_FakeJob(rid), backend=None, bus=None)

    assert sup.is_tracked(rid) is False


@pytest.mark.unit
def test_cancel_stops_tracked_and_reports_unknown() -> None:
    sup, _ = _make()
    rid = RunId(uuid4())
    handle = sup.spawn(_FakeJob(rid), backend=None, bus=None)
    assert sup.cancel(rid) is True
    assert handle.stopped == 1
    assert sup.cancel(RunId(uuid4())) is False  # unknown run id → no-op


@pytest.mark.unit
def test_a_cancel_before_the_worker_registers_stops_it_when_it_does() -> None:
    """Cancel can land while the phase is still launching — reserved, not yet
    registered. Dropped, the run then executed in full."""
    sup, _ = _make()
    rid = RunId(uuid4())
    assert sup.cancel(rid) is False

    late = sup.spawn(_FakeJob(rid), backend=None, bus=None)
    other = sup.spawn(_FakeJob(RunId(uuid4())), backend=None, bus=None)

    assert late.stopped == 1
    assert other.stopped == 0


@pytest.mark.unit
def test_shutdown_terminates_then_kills_all() -> None:
    sup, _ = _make()
    handles = [
        sup.spawn(_FakeJob(RunId(uuid4())), backend=None, bus=None) for _ in range(3)
    ]
    sup.shutdown(grace_seconds=0.0)
    assert all(h.terminated == 1 and h.killed == 1 for h in handles)


@pytest.mark.unit
def test_shutdown_waits_for_an_in_flight_spawn_and_reaps_it() -> None:
    entered = threading.Event()
    release = threading.Event()
    captured: list[_FakeHandle] = []

    def slow_spawn(job: Any, **kwargs: Any) -> _FakeHandle:
        entered.set()
        release.wait(5)
        handle = _FakeHandle(job.run_id)
        captured.append(handle)
        return handle

    supervisor = WorkerSupervisor(spawn=slow_spawn)
    spawn_thread = threading.Thread(
        target=lambda: supervisor.spawn(
            _FakeJob(RunId(uuid4())), backend=None, bus=None
        )
    )
    spawn_thread.start()
    assert entered.wait(5)

    shutdown_thread = threading.Thread(
        target=lambda: supervisor.shutdown(grace_seconds=0.0)
    )
    shutdown_thread.start()
    with supervisor._condition:  # noqa: SLF001 - synchronizing the race under test
        assert supervisor._condition.wait_for(  # noqa: SLF001
            lambda: not supervisor._accepting,
            timeout=5,  # noqa: SLF001
        )
    release.set()
    spawn_thread.join(5)
    shutdown_thread.join(5)

    assert not spawn_thread.is_alive()
    assert not shutdown_thread.is_alive()
    assert len(captured) == 1
    assert captured[0].terminated == 1
    assert captured[0].killed == 1
    with pytest.raises(RuntimeError, match="shutting down"):
        supervisor.spawn(_FakeJob(RunId(uuid4())), backend=None, bus=None)


@pytest.mark.unit
def test_in_flight_counts_a_reaped_worker_until_its_on_exit_returns() -> None:
    """The deploy drain reads ``in_flight``. A worker that has exited is
    forgotten (``is_tracked`` must turn false for the project-DB lock) while its
    ``on_exit`` still publishes and starts the next phase: a drain poll there read
    zero and stopped the API one second into the report."""
    sup, cap = _make()
    rid = RunId(uuid4())
    seen: dict[str, Any] = {}

    def on_exit(_handle: Any) -> None:
        seen["tracked"] = sup.is_tracked(rid)
        seen["in_flight"] = sup.in_flight()

    handle = sup.spawn(_FakeJob(rid), backend=None, bus=None, on_exit=on_exit)
    assert sup.in_flight() == 1

    cap["on_done"](handle)  # the reader thread's terminal callback

    assert seen == {"tracked": False, "in_flight": 1}
    assert sup.in_flight() == 0


@pytest.mark.unit
def test_in_flight_counts_an_in_process_phase_that_live_count_leaves_out() -> None:
    """The report phase runs in the API process: no worker slot (``live_count``
    stays 0) but a restart cuts it short, so the drain must see it."""
    sup, _ = _make()
    release = threading.Event()
    started = threading.Event()

    def phase() -> None:
        started.set()
        release.wait(5)

    thread = sup.submit_in_process("phase-1", phase, name="phase-report")
    started.wait(5)
    assert (sup.live_count(), sup.in_flight()) == (0, 1)

    release.set()
    thread.join(5)
    assert sup.in_flight() == 0


@pytest.mark.unit
def test_live_project_ids_cover_a_reservation_a_worker_and_a_finishing_one() -> None:
    """One account may run one project at a time: admission asks which projects
    have a worker. A reserved launch and a worker whose ``on_exit`` is still
    starting the next phase count, or another project slips in between."""
    seen: dict[str, frozenset[str]] = {}
    cap: dict[str, Any] = {}

    def spawn(job: Any, **kwargs: Any) -> _FakeHandle:
        cap["on_done"] = kwargs["on_done"]
        return _FakeHandle(job.run_id, job.project_id)

    sup = WorkerSupervisor(spawn=spawn)
    assert sup.live_project_ids() == frozenset()

    with sup.reserve(RunId(uuid4()), "reserved"):
        assert sup.live_project_ids() == {"reserved"}
    assert sup.live_project_ids() == frozenset()

    handle = sup.spawn(
        _FakeJob(RunId(uuid4()), "working"),
        backend=None,
        bus=None,
        on_exit=lambda _h: seen.update(finishing=sup.live_project_ids()),
    )
    assert sup.live_project_ids() == {"working"}

    cap["on_done"](handle)

    assert seen["finishing"] == {"working"}
    assert sup.live_project_ids() == frozenset()
