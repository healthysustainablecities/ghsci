"""Shared run terminalization.

The single best-effort "drive a run to its terminal state" sequence, so the three
sites that end a run can't drift on it:

- :meth:`Orchestrator._finalize` — the normal dispatch exit (success / failure /
  cancel), with lineage + staged-path cleanup;
- :meth:`WorkerHandle._finalize_failed` — the apply worker crashed without
  reporting a terminal state (also fails its in-flight tasks first);
- :func:`ghsci.api.run_launcher.fail_owned_run` — a pre-dispatch setup/spawn step
  raised (no bus yet; runs a cleanup callback after).

Each previously hand-rolled the same "best-effort ``complete_run`` → publish SSE
``run_status`` → clear the cancellation flag" trio with its own ``try/except``
logging — four duplicated best-effort blocks on the most correctness-sensitive
path. This module owns that trio once; callers keep only their genuinely-distinct
extras (failing tasks, staged-path cleanup, returning the row).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ghsci.orchestration.events import publish_run_status
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.run import RunProgressWriter, RunStatus

_log = logging.getLogger("ghsci.orchestration.run_finalize")


def finalize_run(
    *,
    run_repo: RunProgressWriter,
    bus: Any | None,
    run_id: RunId,
    status: RunStatus,
    error: str | None,
    retry_as_failed: bool = False,
    emit_lineage: Callable[[RunStatus], None] | None = None,
) -> RunStatus:
    """Best-effort drive ``run_id`` to ``status`` and run the terminal
    side-effects; **never raises**. Returns the status actually persisted
    (``"failed"`` when the requested write failed and ``retry_as_failed``).

    Each step is independently guarded — the durable run row is the record of
    record, so an SSE/lineage hiccup must not strand the run:

    1. persist ``status`` via ``complete_run`` (when ``retry_as_failed``, a failed
       write is retried once as ``"failed"`` — Codex M6 review #22: a failed
       terminal write must still leave the run terminal);
    2. publish the SSE ``run_status`` (skipped when ``bus is None``);
    3. ``emit_lineage(final_status)`` if given — invoked between publish and clear
       to match the orchestrator's prior ordering;
    4. clear the per-run cancellation flag (skipped when ``bus is None``).

    ``bus=None`` is the pre-dispatch caller (``fail_owned_run``) that has no event
    bus yet; it gets just the durable ``complete_run``.
    """
    final = status
    try:
        run_repo.complete_run(
            run_id, status=status, completed_at=datetime.now(UTC), error=error
        )
    except Exception as exc:
        _log.exception("complete_run failed for run %s (status=%s)", run_id, status)
        if retry_as_failed:
            final = "failed"
            try:
                run_repo.complete_run(
                    run_id,
                    status="failed",
                    completed_at=datetime.now(UTC),
                    error=f"complete_run failed: {type(exc).__name__}: {exc}",
                )
            except Exception:
                _log.exception(
                    "second complete_run also failed for run %s; the row may stay "
                    "non-terminal until startup reconciliation",
                    run_id,
                )
    if bus is not None:
        try:
            publish_run_status(bus, run_id, final)
        except Exception:
            _log.debug("publish_run_status failed for %s", run_id, exc_info=True)
    if emit_lineage is not None:
        try:
            emit_lineage(final)
        except Exception:
            _log.debug("lineage emission failed for %s", run_id, exc_info=True)
    if bus is not None:
        try:
            bus.clear_cancellation(run_id)
        except Exception:
            _log.debug("clear_cancellation failed for %s", run_id, exc_info=True)
    return final


__all__ = ["finalize_run"]
