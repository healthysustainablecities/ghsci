from __future__ import annotations

import asyncio
import inspect
import logging
import time
from contextlib import suppress
from pathlib import Path
from typing import Dict, List, Optional

from ghsci.api.services import job_logs
from ghsci.api.services.job_status import emit_job_update, update_job_record

logger = logging.getLogger(__name__)


class StepManager:
    """Track logical steps for a job and publish consistent status/progress updates.

    This helper is designed to be used from a *single coroutine* (typically the
    indicator worker). It does not attempt to provide cross-task synchronization.

    Args:
        job_id: Identifier for the job being executed.
        steps: Ordered list of logical step keys.
        indicator: Optional indicator identifier for downstream logging/metrics.
    """

    _STATUS_MAP = {
        "initializing": "running",
        "completed": "completed",
        "failed": "failed",
    }

    def __init__(
        self,
        job_id: str,
        steps: List[str],
        indicator: Optional[str] = None,
        *,
        log_path: Optional[Path] = None,
    ) -> None:
        if not steps:
            raise ValueError("steps must be a non-empty list of step keys")

        lookup: Dict[str, int] = {}
        for idx, key in enumerate(steps):
            if key in lookup:
                raise ValueError(f"Duplicate step '{key}' in steps list")
            lookup[key] = idx

        self.job_id = job_id
        self.steps = steps
        self._step_lookup = lookup
        self._total_steps = len(steps)
        self._last_message: Optional[str] = None
        self._last_step: Optional[str] = None
        self.step_index: int = -1
        self.indicator = indicator
        self.log_path: Optional[Path] = Path(log_path) if log_path else None
        # step_key -> monotonic start time
        self.step_start_times: Dict[str, float] = {}

    def _append_log_line(self, message: str, level: str, *, caller_depth: int) -> None:
        """Append a human-readable log line with caller attribution.

        caller_depth counts stack frames *above* this method.
        - 1 would attribute to our direct caller.
        """
        try:
            frame = inspect.currentframe()
            caller = frame
            for _ in range(max(0, caller_depth)):
                caller = caller.f_back if caller else None
            file_name = caller.f_code.co_filename.split("/")[-1] if caller else "?"
            line_no = caller.f_lineno if caller else 0

            prefix = f"[{level.upper()}] ({file_name}:{line_no}): "
            if self.log_path:
                job_logs.append(self.log_path, prefix + message)
        except Exception as exc:  # pragma: no cover - logging best effort
            logger.warning(
                "Failed to write log for job %s: %s", self.job_id, exc, exc_info=True
            )
        finally:
            # Avoid reference cycles from frames
            try:
                del frame  # type: ignore[name-defined]
            except Exception:
                pass

    def _log_internal(self, message: str, level: str = "info") -> None:
        """Log a message originating from StepManager internals.

        This keeps `StepManager.log(...)` simple for callers while still allowing
        internal messages (e.g. duration logs) to point at the *external* caller.
        """
        # Stack: _append_log_line -> _log_internal -> (StepManager method) -> external caller
        self._append_log_line(message, level, caller_depth=3)

    async def next_step(
        self,
        step_key: str,
        message: Optional[str] = None,
        *,
        status_override: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        """Advance to ``step_key`` and persist status/progress.

        Args:
            step_key: Logical step identifier from ``steps``.
            message: Optional human-friendly message to log/persist.
            status_override: Explicit job status to persist (e.g., "cancelled").
            error: Optional error string to persist alongside the status.
        """
        step_lookup = self._step_lookup
        idx = step_lookup.get(step_key)
        if idx is None:
            raise ValueError(f"Unknown step '{step_key}'. Known steps: {self.steps}")

        if idx <= self.step_index:
            return  # Ignore non-forward moves.

        steps = self.steps
        step_start_times = self.step_start_times

        # Duration logging for the prior step.
        if self.step_index >= 0:
            prev_step = steps[self.step_index]
            start = step_start_times.get(prev_step)
            if start is not None:
                duration = time.monotonic() - start
                self._log_internal(f"Step '{prev_step}' completed in {duration:.1f}s")

        self.step_index = idx
        progress = (self.step_index + 1) / self._total_steps
        step_start_times[step_key] = time.monotonic()

        status_update = status_override or self._STATUS_MAP.get(step_key)
        if status_update == "completed":
            progress = 1.0

        effective_message = message if message else self._last_message

        job = await update_job_record(
            self.job_id,
            status=status_update,
            indicator_id=self.indicator,
            progress=progress,
            error=error,
        )

        if job is None:
            raise RuntimeError(
                f"Job {self.job_id} missing while updating step '{step_key}'"
            )

        await emit_job_update(
            job,
            job_id=self.job_id,
            indicator_id=self.indicator,
            step=step_key,
            message=effective_message,
            error=error,
        )

        if message:
            self._last_message = message
        self._last_step = step_key

        if message:
            self._log_internal(message)

    async def update_progress(
        self,
        progress: float,
        message: Optional[str] = None,
        *,
        error: Optional[str] = None,
    ) -> None:
        """Update job progress/Message without advancing to a new step."""
        if self._last_step is None:
            raise RuntimeError(
                "Cannot update progress before calling next_step at least once"
            )

        clamped_progress = max(0.0, min(1.0, progress))
        job = await update_job_record(
            self.job_id,
            indicator_id=self.indicator,
            progress=clamped_progress,
            error=error,
        )
        if job is None:
            raise RuntimeError(
                f"Job {self.job_id} missing while updating progress for '{self._last_step}'"
            )

        effective_message = message if message else self._last_message
        await emit_job_update(
            job,
            job_id=self.job_id,
            indicator_id=self.indicator,
            step=self._last_step,
            message=effective_message,
            error=error,
        )

        if message:
            self._last_message = message

    def log(self, message: str, level: str = "info") -> None:
        """Append a human-readable log line with level and caller context."""
        # Stack: _append_log_line -> log -> external caller
        self._append_log_line(message, level, caller_depth=2)


async def with_heartbeat(
    operation_name: str,
    coro_or_func,
    stepper: StepManager,
    interval: int = 30,
):
    """Wrap an operation with periodic heartbeat logs."""
    start_time = time.monotonic()

    async def heartbeat():
        while True:
            await asyncio.sleep(interval)
            elapsed = time.monotonic() - start_time
            try:
                stepper.log(f"{operation_name} still running ({elapsed:.0f}s elapsed)")
            except Exception:  # pragma: no cover - log best effort
                logger.warning(
                    "Heartbeat log failed for %s", operation_name, exc_info=True
                )

    heartbeat_task = asyncio.create_task(
        heartbeat(), name=f"{operation_name}-heartbeat"
    )
    try:
        # Support:
        # - coroutine object / awaitable
        # - callable returning a value
        # - callable returning an awaitable
        if callable(coro_or_func):
            result = coro_or_func()
        else:
            result = coro_or_func
        if inspect.isawaitable(result):
            return await result
        return result
    finally:
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
