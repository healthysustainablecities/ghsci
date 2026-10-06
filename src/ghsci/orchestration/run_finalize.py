"""Shared run terminalization.

The single "drive a run to its terminal state" sequence, so that **every** path
that ends a run goes through one place:

- :meth:`Orchestrator._finalize` — the normal dispatch exit (success / failure /
  cancel), with lineage + staged-path cleanup;
- :func:`ghsci.orchestration.worker_runner.apply_event` — **normal** subprocess
  completion, replayed from the worker's fd-3 ``RunComplete`` event;
- :meth:`WorkerHandle._finalize_unreported` — the worker exited without reporting
  a terminal state: a crash or breached ceiling (failed), or a cancel that had
  to be killed (cancelled); settles its in-flight tasks first;
- :func:`ghsci.launch.run_launcher.fail_owned_run` — a pre-dispatch setup/spawn step
  raised (no bus yet; runs a cleanup callback after).

The second one is why this matters now. It used to hand-roll the same trio
directly against the backend, so ``finalize_run`` was reached only when a run
*crashed*. Hanging workflow advancement off this module in that state would have
produced a system that advances when a phase fails and hangs when it succeeds —
visible only on the happy path. ADR 0003 D9 makes convergence a prerequisite for
the engine rather than a cleanup task.

Each step is independently guarded — the durable run row is the record of
record, so an SSE or lineage hiccup must not strand a run. Callers keep only
their genuinely distinct extras (failing tasks, staged-path cleanup, returning
the row).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from ghsci.orchestration.events import OrchestratorBus, publish_run_status
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.backend import OrchestrationProgressBackend
from ghsci.storage.interfaces.incident import FailureEnvelope
from ghsci.storage.interfaces.run import RunProgressWriter, RunStatus

_log = logging.getLogger("ghsci.orchestration.run_finalize")


def finalize_run(
    *,
    run_repo: RunProgressWriter,
    bus: OrchestratorBus | None,
    run_id: RunId,
    status: RunStatus,
    error: str | None,
    retry_as_failed: bool = False,
    emit_lineage: Callable[[RunStatus], None] | None = None,
    failure: FailureEnvelope | None = None,
    incident_backend: OrchestrationProgressBackend | None = None,
    completed_at: datetime | None = None,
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

    ``failure`` + ``incident_backend`` select the incident-atomic write: the
    incident row and the terminal run state commit together, so a failure can
    never be persisted without the record that explains it. Both are required
    together; a ``failure`` with no recorder falls back to a plain
    ``complete_run`` rather than dropping the envelope silently.

    ``completed_at`` defaults to now, and is passed explicitly by the worker
    path: a subprocess failure happened when the worker saw it, not when the
    parent got round to reading its pipe.
    """
    finished = completed_at or datetime.now(UTC)
    final = status
    try:
        if failure is not None and incident_backend is not None:
            incident_backend.complete_run_with_incident(
                run_id,
                failure=failure,
                status=status,
                completed_at=finished,
                error=error or failure.technical_summary,
            )
        else:
            run_repo.complete_run(
                run_id, status=status, completed_at=finished, error=error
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
            except PreconditionFailedError:
                # The FIRST write landed and raised afterwards (e.g. on the
                # RETURNING read): the row is already terminal and the guard
                # refused overwriting it with "failed" — which used to
                # silently corrupt a landed success. The row is the record
                # of record; report what it actually holds.
                try:
                    final = run_repo.get(run_id).status
                except Exception:
                    _log.exception(
                        "run %s is terminal but unreadable after the refused "
                        "retry; reporting 'failed'",
                        run_id,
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
