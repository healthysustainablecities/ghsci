from __future__ import annotations

import signal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

import ghsci.orchestration.worker_runner as worker_runner
from ghsci.orchestration.resource_budget import (
    WorkerResourceBudget,
    WorkerResourceSample,
    allocated_tree_bytes,
    effective_apply_capacity,
    memory_capacity,
    scratch_capacity,
)
from ghsci.orchestration.worker_runner import WorkerHandle
from ghsci.storage.ids import RunId

pytestmark = pytest.mark.unit


class _FakeProc:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def poll(self) -> None:
        return None


def _handle(proc: Any) -> WorkerHandle:
    return WorkerHandle(
        run_id=RunId(uuid4()), proc=proc, read_fd=-1, backend=None, bus=None
    )


def test_capacity_is_the_stricter_of_operator_and_ram_limits() -> None:
    gib = 1024**3
    assert (
        memory_capacity(
            total_memory_bytes=16 * gib,
            reserve_bytes=2 * gib,
            worker_limit_bytes=6 * gib,
        )
        == 2
    )
    assert (
        effective_apply_capacity(
            configured_max=3,
            total_memory_bytes=16 * gib,
            reserve_bytes=2 * gib,
            worker_limit_bytes=6 * gib,
        )
        == 2
    )
    assert (
        effective_apply_capacity(
            configured_max=3,
            total_memory_bytes=4 * gib,
            reserve_bytes=2 * gib,
            worker_limit_bytes=6 * gib,
        )
        == 0
    )


def test_zero_memory_limit_disables_ram_derived_capacity() -> None:
    assert (
        memory_capacity(total_memory_bytes=1, reserve_bytes=999, worker_limit_bytes=0)
        is None
    )
    assert (
        effective_apply_capacity(
            configured_max=7,
            total_memory_bytes=1,
            reserve_bytes=999,
            worker_limit_bytes=0,
        )
        == 7
    )


def test_scratch_capacity_can_be_the_stricter_admission_limit() -> None:
    gib = 1024**3
    assert scratch_capacity(free_bytes=39 * gib, worker_limit_bytes=20 * gib) == 1
    assert (
        effective_apply_capacity(
            configured_max=3,
            total_memory_bytes=64 * gib,
            reserve_bytes=2 * gib,
            worker_limit_bytes=12 * gib,
            scratch_free_bytes=39 * gib,
            worker_scratch_limit_bytes=20 * gib,
        )
        == 1
    )


def test_scratch_capacity_reserves_only_live_workers_remaining_allowance() -> None:
    gib = 1024**3
    # Two live workers have each consumed 10 of their 20 GiB allowance. Free
    # space is 40 GiB; reserve their remaining 20, leaving one new full slot.
    assert (
        scratch_capacity(
            free_bytes=40 * gib,
            worker_limit_bytes=20 * gib,
            live_workers=2,
            live_allocated_bytes=(10 * gib, 10 * gib),
        )
        == 3
    )


def test_allocated_tree_ignores_symlinks(tmp_path: Path) -> None:
    payload = tmp_path / "payload"
    payload.write_bytes(b"x" * 4096)
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "more").write_bytes(b"y" * 4096)
    (tmp_path / "alias").symlink_to(payload)
    allocated = allocated_tree_bytes(tmp_path)
    assert allocated >= 8192
    assert allocated < 8192 * 3


def test_memory_budget_terminates_then_kills_process_group(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proc = _FakeProc(pid=9911)
    handle = _handle(proc)
    handle._resource_budget = WorkerResourceBudget(
        memory_bytes=100, scratch_bytes=0, poll_interval_s=0.001
    )
    handle._scratch_root = tmp_path
    monkeypatch.setattr(
        worker_runner,
        "sample_worker",
        lambda *_: WorkerResourceSample(rss_bytes=101, scratch_bytes=0),
    )
    monkeypatch.setattr(worker_runner, "_STOP_GRACE_S", 0.0)
    monkeypatch.setattr(worker_runner.os, "getpgid", lambda pid: pid)
    signals: list[int] = []
    monkeypatch.setattr(
        worker_runner.os, "killpg", lambda _pgid, sig: signals.append(sig)
    )

    handle._monitor_resources()

    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert handle.resource_snapshot()["termination_reason"].startswith(
        "worker memory budget exceeded"
    )


def test_a_full_disk_is_named_while_another_worker_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With one worker live the disk leaves 1 slot, never 0, so the reason used
    to fall through to the generic RAM-and-disk line."""
    import ghsci.orchestration.resource_budget as budget
    from ghsci.settings.deployment import ExecutorSettings

    monkeypatch.setattr(budget, "available_storage_bytes", lambda _path: 5 << 30)
    monkeypatch.setattr(
        budget.psutil, "virtual_memory", lambda: type("M", (), {"total": 128 << 30})()
    )
    admission = budget.ApplyAdmission(
        executor=ExecutorSettings(),
        scratch_root=Path("/data/scratch"),
        live_count=lambda: 1,
        live_scratch_bytes=lambda: (0,),
    )

    assert not admission.available()
    assert admission.reason().startswith("not enough free disk for an apply worker")
