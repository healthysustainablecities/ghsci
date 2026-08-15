"""Pure worker capacity and resource sampling primitives.

No daemon or external scheduler is required: the API parent owns admission and
samples the exact process tree it spawned. Keeping policy here makes the safety
math independently testable and keeps psutil details out of HTTP/workflow code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import psutil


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


def effective_apply_capacity(
    *,
    configured_max: int,
    total_memory_bytes: int,
    reserve_bytes: int,
    worker_limit_bytes: int,
) -> int:
    ram_slots = memory_capacity(
        total_memory_bytes=total_memory_bytes,
        reserve_bytes=reserve_bytes,
        worker_limit_bytes=worker_limit_bytes,
    )
    return configured_max if ram_slots is None else min(configured_max, ram_slots)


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
