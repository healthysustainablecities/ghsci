"""Pure worker capacity and resource sampling primitives.

No daemon or external scheduler is required: the API parent owns admission and
samples the exact process tree it spawned. Keeping policy here makes the safety
math independently testable and keeps psutil details out of HTTP/workflow code.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import psutil

if TYPE_CHECKING:
    from ghsci.settings.deployment import ExecutorSettings


@dataclass(frozen=True)
class WorkerResourceBudget:
    memory_bytes: int = 0
    scratch_bytes: int = 0
    poll_interval_s: float = 2.0


@dataclass(frozen=True)
class WorkerResourceSample:
    rss_bytes: int
    scratch_bytes: int


def memory_capacity(
    *, total_memory_bytes: int, reserve_bytes: int, worker_limit_bytes: int
) -> int | None:
    """Return RAM-derived worker slots, or ``None`` when budgeting is disabled."""
    if worker_limit_bytes <= 0:
        return None
    usable = max(0, total_memory_bytes - reserve_bytes)
    return usable // worker_limit_bytes


def scratch_capacity(
    *,
    free_bytes: int,
    worker_limit_bytes: int,
    live_workers: int = 0,
    live_allocated_bytes: tuple[int, ...] = (),
) -> int | None:
    """Return total safe worker slots after reserving live workers' allowance.

    ``free_bytes`` already excludes scratch those workers have allocated. We
    reserve only each worker's *remaining* allowance, then derive how many new
    complete allowances fit. Missing samples (reserved/mid-spawn workers) count
    as zero consumed and therefore reserve their full budget.
    """
    if worker_limit_bytes <= 0:
        return None
    consumed = sum(
        min(worker_limit_bytes, max(0, value))
        for value in live_allocated_bytes[:live_workers]
    )
    remaining_reserved = max(0, live_workers * worker_limit_bytes - consumed)
    unreserved_free = max(0, free_bytes - remaining_reserved)
    return live_workers + unreserved_free // worker_limit_bytes


def available_storage_bytes(path: Path) -> int:
    """Free bytes on ``path``'s volume, walking to an existing parent."""
    candidate = path.resolve(strict=False)
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    try:
        return int(shutil.disk_usage(candidate).free)
    except OSError:
        return 0


def effective_apply_capacity(
    *,
    configured_max: int,
    total_memory_bytes: int,
    reserve_bytes: int,
    worker_limit_bytes: int,
    scratch_free_bytes: int | None = None,
    worker_scratch_limit_bytes: int = 0,
    live_workers: int = 0,
    live_scratch_bytes: tuple[int, ...] = (),
) -> int:
    ram_slots = memory_capacity(
        total_memory_bytes=total_memory_bytes,
        reserve_bytes=reserve_bytes,
        worker_limit_bytes=worker_limit_bytes,
    )
    capacities = [configured_max]
    if ram_slots is not None:
        capacities.append(ram_slots)
    if scratch_free_bytes is not None:
        disk_slots = scratch_capacity(
            free_bytes=scratch_free_bytes,
            worker_limit_bytes=worker_scratch_limit_bytes,
            live_workers=live_workers,
            live_allocated_bytes=live_scratch_bytes,
        )
        if disk_slots is not None:
            capacities.append(disk_slots)
    return min(capacities)


def process_tree_rss(pid: int) -> int:
    """RSS for the worker and live descendants; disappearing processes count 0."""
    try:
        root = psutil.Process(pid)
        processes = [root, *root.children(recursive=True)]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0
    total = 0
    for proc in processes:
        try:
            total += int(proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total


def allocated_tree_bytes(root: Path) -> int:
    """Allocated bytes below ``root`` without following symlinks."""
    try:
        entries = os.scandir(root)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return 0
    total = 0
    with entries:
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    total += allocated_tree_bytes(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    stat = entry.stat(follow_symlinks=False)
                    total += int(getattr(stat, "st_blocks", 0) * 512 or stat.st_size)
            except (FileNotFoundError, PermissionError):
                continue
    return total


def sample_worker(pid: int, scratch_root: Path) -> WorkerResourceSample:
    return WorkerResourceSample(
        rss_bytes=process_tree_rss(pid),
        scratch_bytes=allocated_tree_bytes(scratch_root),
    )


class ApplyAdmission:
    """The apply-worker admission decision plus its operator-facing narration.

    Extracted from ``create_app_from_deployment`` closures: the arithmetic
    already lived here, but the POLICY — which limit wins, and what an operator
    is told when a phase stays queued — was composed in the API factory, which
    is construction code, not the place capacity rules live. The engine calls
    :meth:`available` before promoting a phase; a ``False`` leaves it queued
    for the next reconciliation sweep, and :meth:`reason` is composed only
    after a refusal, so its cost never lands on the admitting path.

    ``live_count`` / ``live_scratch_bytes`` are injected callables (the
    supervisor is the authority): RAM and scratch belong to the subprocess,
    and an in-process phase (tests, dev) costs none of either budget.
    """

    def __init__(
        self,
        *,
        executor: ExecutorSettings,
        scratch_root: Path,
        live_count: Callable[[], int],
        live_scratch_bytes: Callable[[], tuple[int, ...]],
    ) -> None:
        self._executor = executor
        self._scratch_root = scratch_root
        self._live_count = live_count
        self._live_scratch_bytes = live_scratch_bytes

    def available(self) -> bool:
        """Whether another apply worker fits operator, RAM, and disk limits."""
        executor = self._executor
        live = self._live_count()
        capacity = effective_apply_capacity(
            configured_max=executor.max_concurrent_applies,
            total_memory_bytes=int(psutil.virtual_memory().total),
            reserve_bytes=executor.host_memory_reserve_bytes,
            worker_limit_bytes=executor.worker_memory_limit_bytes,
            scratch_free_bytes=available_storage_bytes(self._scratch_root),
            worker_scratch_limit_bytes=executor.worker_scratch_limit_bytes,
            live_workers=live,
            live_scratch_bytes=self._live_scratch_bytes(),
        )
        return live < capacity

    def reason(self) -> str:
        """Why a phase could not be promoted, in numbers an operator can act on.

        The scratch term is the one that bites in practice: a worker is
        budgeted ``worker_scratch_limit_bytes`` up front, so a disk sitting
        just under that reports capacity 0 and every promotion is refused —
        silently, until this string existed.
        """
        executor = self._executor
        gb = float(1 << 30)
        max_applies = executor.max_concurrent_applies
        worker_scratch = executor.worker_scratch_limit_bytes
        worker_memory = executor.worker_memory_limit_bytes
        host_reserve = executor.host_memory_reserve_bytes
        live = self._live_count()
        if live >= max_applies:
            return (
                f"{live} apply worker(s) already running, and the configured "
                f"limit is {max_applies}"
            )
        free = available_storage_bytes(self._scratch_root)
        disk_slots = (
            None
            if free is None
            else scratch_capacity(
                free_bytes=free,
                worker_limit_bytes=worker_scratch,
                live_workers=live,
                live_allocated_bytes=self._live_scratch_bytes(),
            )
        )
        if disk_slots is not None and free is not None and disk_slots <= live:
            return (
                f"not enough free disk for an apply worker: {free / gb:.1f} GB "
                f"free under {self._scratch_root}, and each worker is budgeted "
                f"{worker_scratch / gb:.1f} GB "
                "(GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES) — free disk or "
                "lower the budget"
            )
        ram_slots = memory_capacity(
            total_memory_bytes=int(psutil.virtual_memory().total),
            reserve_bytes=host_reserve,
            worker_limit_bytes=worker_memory,
        )
        if ram_slots == 0:
            return (
                "not enough RAM for an apply worker: each is budgeted "
                f"{worker_memory / gb:.1f} GB with "
                f"{host_reserve / gb:.1f} GB reserved for the host"
            )
        return (
            f"{live} apply worker(s) running; capacity is limited by RAM "
            f"({ram_slots}) and disk ({disk_slots}) slots"
        )
