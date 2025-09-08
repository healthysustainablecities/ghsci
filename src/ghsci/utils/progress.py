"""
Progress facade with smart backend selection.

Public API:
- counter(total, desc="Processing", unit="item", enabled=True) -> ProgressCounter
- spinner(desc="Working", enabled=True) -> ContextManager
- multi() -> ContextManager[MultiProgress]

Backend Selection:
1. Rich: When available (preferred)
2. tqdm: When available (notebooks/terminals)
3. Simple Fallback: All other environments
"""

from __future__ import annotations

import contextlib
import sys
import time
from typing import Any, Iterator, Optional, Protocol


# Backend Detection
def _is_rich_available() -> bool:
    try:
        import rich  # noqa: F401

        return True
    except ImportError:
        return False


def _is_tqdm_available() -> bool:
    try:
        import tqdm  # noqa: F401

        return True
    except ImportError:
        return False


_RICH_AVAILABLE = _is_rich_available()
_TQDM_AVAILABLE = _is_tqdm_available()


# Progress Counter Protocol
class ProgressCounter(Protocol):
    def update(self, n: int = 1, note: Optional[str] = None) -> None:
        ...

    def finish(self) -> None:
        ...


# Rich Implementation
if _RICH_AVAILABLE:
    from rich.console import Console as _RichConsole
    from rich.progress import BarColumn, MofNCompleteColumn
    from rich.progress import Progress as _RichProgress
    from rich.progress import (
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )

    class _RichCounter:
        def __init__(self, total: Optional[int], desc: str, unit: str):
            self._progress = _RichProgress(
                SpinnerColumn(),
                TextColumn("{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                transient=False,
                expand=True,
                console=_RichConsole(),
            )
            self._progress.start()
            self._task_id = self._progress.add_task(desc, total=total)
            self._base_desc = desc

        def update(self, n: int = 1, note: Optional[str] = None) -> None:
            desc = self._base_desc
            if note:
                desc = f"{self._base_desc} - {note}"
            self._progress.update(self._task_id, advance=n, description=desc)

        def finish(self) -> None:
            self._progress.stop()

    class _RichMultiProgress:
        def __init__(self):
            self._progress = _RichProgress(
                SpinnerColumn(),
                TextColumn("{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                TimeRemainingColumn(),
                transient=False,
                expand=True,
                console=_RichConsole(),
            )

        def __enter__(self):
            self._progress.start()
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            self._progress.stop()

        def add_task(
            self, description: str, *, total: Optional[int] = None, unit: str = "item"
        ):
            task_id = self._progress.add_task(description, total=total)
            return _MultiTask(self._progress, task_id)


# tqdm Implementation
if _TQDM_AVAILABLE:
    from tqdm.auto import tqdm as _tqdm

    class _TqdmCounter:
        def __init__(self, total: Optional[int], desc: str, unit: str):
            self._bar = _tqdm(
                total=total, desc=desc, unit=unit, dynamic_ncols=True, leave=True
            )
            self._base_desc = desc

        def update(self, n: int = 1, note: Optional[str] = None) -> None:
            if note:
                new_desc = f"{self._base_desc} - {note}" if self._base_desc else note
                self._bar.set_description(new_desc)

            if n > 0:
                self._bar.update(n)
            elif note:
                self._bar.refresh()

        def finish(self) -> None:
            self._bar.close()


# Simple Fallback Implementation
class _SimpleCounter:
    def __init__(self, total: Optional[int], desc: str, unit: str, enabled: bool):
        self.total = int(total) if total is not None else None
        self.desc = desc
        self.unit = unit
        self.enabled = enabled and sys.stdout.isatty()
        self.current = 0
        self.last_update = 0.0
        self._current_note: Optional[str] = None
        self._last_line_length = 0

    def update(self, n: int = 1, note: Optional[str] = None) -> None:
        if not self.enabled:
            return

        old_current = self.current
        self.current += n
        now = time.time()

        if note is not None:
            self._current_note = note

        should_print = (
            self.current != old_current
            or (now - self.last_update) > 0.5
            or (note is not None)
        )

        if should_print:
            self._print_status()
            self.last_update = now

    def finish(self) -> None:
        if not self.enabled:
            return
        self._print_status(final=True)
        sys.stdout.write("\n")
        sys.stdout.flush()

    def _print_status(self, final: bool = False) -> None:
        if self.total is not None:
            if final:
                progress_info = f"{self.total}/{self.total} {self.unit}"
                percentage = "100.0%"
            elif self.current > 0:
                progress_info = f"{self.current}/{self.total} {self.unit}"
                percentage = f"{min(100.0, (self.current / self.total) * 100.0):.1f}%"
            else:
                progress_info = ""
                percentage = ""
        else:
            progress_info = f"{self.current} {self.unit}"
            percentage = ""

        line_parts = [self.desc]

        if progress_info:
            line_parts.append(progress_info)

        if percentage:
            line_parts.append(f"({percentage})")

        if self._current_note:
            line_parts.append(f"- {self._current_note}")

        if final:
            line_parts.append("✓")

        if len(line_parts) == 1:
            line = line_parts[0]
        else:
            line = f"{line_parts[0]}: {' '.join(line_parts[1:])}"

        sys.stdout.write(f'\r{" " * self._last_line_length}\r{line}')
        self._last_line_length = len(line)
        sys.stdout.flush()


class _SimpleMultiProgress:
    def __init__(self):
        self._tasks: list[_SimpleCounter] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        for task in self._tasks:
            try:
                task.finish()
            except Exception:
                pass

    def add_task(
        self, description: str, *, total: Optional[int] = None, unit: str = "item"
    ):
        task_counter = _SimpleCounter(total, description, unit, enabled=True)
        self._tasks.append(task_counter)
        return _MultiTask(None, task_counter)


# Multi-task Progress
class _MultiTask:
    def __init__(self, impl, task_id_or_counter):
        self._impl = impl
        self._id = task_id_or_counter

    def update(
        self,
        advance: int = 1,
        *,
        description: Optional[str] = None,
        note: Optional[str] = None,
    ):
        if self._impl is not None:
            desc = description or (f"{note}" if note else None)
            self._impl.update(self._id, advance=advance, description=desc)
        else:
            self._id.update(advance, note=note or description)


# No-op Implementation
class _SilentCounter:
    def update(self, n: int = 1, note: Optional[str] = None) -> None:
        pass

    def finish(self) -> None:
        pass


class _SilentMultiTask:
    def update(
        self,
        advance: int = 1,
        *,
        description: Optional[str] = None,
        note: Optional[str] = None,
    ):
        pass


# Public API Functions
def counter(
    total: Optional[int],
    *,
    desc: str = "Processing",
    unit: str = "item",
    enabled: bool = True,
) -> ProgressCounter:
    if not enabled or not sys.stdout.isatty():
        return _SilentCounter()

    if _RICH_AVAILABLE:
        return _RichCounter(total, desc, unit)
    elif _TQDM_AVAILABLE:
        return _TqdmCounter(total, desc, unit)
    else:
        return _SimpleCounter(total, desc, unit, enabled)


@contextlib.contextmanager
def spinner(desc: str = "Working", *, enabled: bool = True) -> Iterator[None]:
    if not enabled or not sys.stdout.isatty():
        yield
        return

    if _RICH_AVAILABLE:
        from rich.console import Console

        console = Console()
        with console.status(desc):
            yield
    else:
        sys.stdout.write(f"{desc}...")
        sys.stdout.flush()
        try:
            yield
        finally:
            sys.stdout.write(" ✓\n")
            sys.stdout.flush()


@contextlib.contextmanager
def multi() -> Iterator[Any]:
    if not sys.stdout.isatty():

        class _SilentMultiProgress:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

            def add_task(
                self,
                description: str,
                *,
                total: Optional[int] = None,
                unit: str = "item",
            ):
                return _SilentMultiTask()

        with _SilentMultiProgress() as progress:
            yield progress
        return

    if _RICH_AVAILABLE:
        with _RichMultiProgress() as progress:
            yield progress
    else:
        with _SimpleMultiProgress() as progress:
            yield progress


# Legacy API Compatibility
def get_progress_indicator(
    total: int,
    description: str = "Processing",
    unit: str = "item",
    enabled: bool = True,
):
    return counter(total, desc=description, unit=unit, enabled=enabled)


def get_download_progress(
    total: Optional[int] = None, description: str = "Downloading", enabled: bool = True
):
    return counter(total, desc=description, unit="bytes", enabled=enabled)
