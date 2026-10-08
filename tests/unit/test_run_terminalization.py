"""Tier 2 — every terminal run path goes through one finalizer.

ADR 0003 D9. Workflow advancement will be signalled from ``finalize_run`` after
its durable commit, which is only correct if *every* way a run ends reaches it.

Normal subprocess completion did not. ``apply_event`` hand-rolled the same
"complete → publish → clear cancellation" trio straight against the backend, so
``finalize_run`` was reached only when a run crashed. A hook added there would
have advanced the workflow on failure and hung it on success — the kind of bug
that passes every failure test and breaks the happy path.

These tests exist because that asymmetry is invisible: both paths produce a
terminal run row, and nothing about the observable state says which function
wrote it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration import worker_runner
from ghsci.orchestration.run_finalize import finalize_run
from ghsci.orchestration.worker_ipc import RunComplete
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.incident import FailureEnvelope

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)


class _RunRepo:
    def __init__(self) -> None:
        self.completed: list[dict[str, Any]] = []

    def complete_run(self, run_id: Any, **kwargs: Any) -> None:
        self.completed.append({"run_id": run_id, **kwargs})


class _Backend:
    """The subset of GlobalBackend that terminalization touches."""

    def __init__(self) -> None:
        self.run = _RunRepo()
        self.incidents: list[dict[str, Any]] = []

    def complete_run_with_incident(self, run_id: Any, **kwargs: Any) -> None:
        self.incidents.append({"run_id": run_id, **kwargs})


def _envelope() -> FailureEnvelope:
    return FailureEnvelope(
        incident_id=str(uuid4()),
        error_code="worker_crashed",
        component="worker",
        operation="run",
        user_message="Data preparation could not finish.",
        technical_summary="segfault in GDAL",
        occurred_at=NOW,
        severity="fatal",
    )


def _run_complete(*, failure: FailureEnvelope | None = None) -> RunComplete:
    return RunComplete(
        run_id=RunId(uuid4()),
        status="failed" if failure else "succeeded",
        completed_at=NOW,
        error=None,
        failure=failure,
    )


def test_normal_subprocess_completion_goes_through_the_finalizer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The case that was bypassing it, and the reason these tests exist."""
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        worker_runner,
        "finalize_run",
        lambda **kwargs: seen.append(kwargs) or kwargs["status"],
    )

    event = _run_complete()
    worker_runner.apply_event(event, backend=_Backend(), bus=None)  # type: ignore[arg-type]

    assert len(seen) == 1, "a successful run must not bypass the finalizer"
    assert seen[0]["run_id"] == event.run_id
    assert seen[0]["status"] == "succeeded"


def test_a_failing_subprocess_completion_also_goes_through_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        worker_runner,
        "finalize_run",
        lambda **kwargs: seen.append(kwargs) or kwargs["status"],
    )

    failure = _envelope()
    worker_runner.apply_event(
        _run_complete(failure=failure),
        backend=_Backend(),  # type: ignore[arg-type]
        bus=None,
    )

    assert len(seen) == 1
    assert seen[0]["failure"] is failure


def test_the_worker_timestamp_is_preserved_not_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subprocess failure happened when the worker saw it.

    Stamping it with the parent's clock would date every terminal state to the
    moment the reader thread got round to the pipe, which on a busy process is
    not when the work finished.
    """
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        worker_runner,
        "finalize_run",
        lambda **kwargs: seen.append(kwargs) or kwargs["status"],
    )

    worker_runner.apply_event(
        _run_complete(),
        backend=_Backend(),  # type: ignore[arg-type]
        bus=None,
    )
    assert seen[0]["completed_at"] == NOW


def test_a_subprocess_failure_whose_incident_cannot_be_written_still_ends_failed() -> (
    None
):
    """The worker's run-scoped incident is written before the terminal state.

    Without the retry, an incident write that fails leaves the run running
    until startup reconciliation.
    """

    class _NoIncidents(_Backend):
        def complete_run_with_incident(self, run_id: Any, **kwargs: Any) -> None:
            raise RuntimeError("incident store unavailable")

    backend = _NoIncidents()
    status = worker_runner.apply_event(
        _run_complete(failure=_envelope()),
        backend=backend,  # type: ignore[arg-type]
        bus=None,
    )

    assert status == "failed"
    assert [c["status"] for c in backend.run.completed] == ["failed"]


def test_a_failure_envelope_takes_the_incident_atomic_write() -> None:
    """The incident and the terminal run state commit together.

    Two separate writes would let a crash between them persist a failure with
    no record of what it was.
    """
    backend = _Backend()
    failure = _envelope()

    finalize_run(
        run_repo=backend.run,  # type: ignore[arg-type]
        bus=None,
        run_id=RunId(uuid4()),
        status="failed",
        error=None,
        failure=failure,
        incident_backend=backend,  # type: ignore[arg-type]
        completed_at=NOW,
    )

    assert len(backend.incidents) == 1
    assert backend.incidents[0]["failure"] is failure
    # The plain path must not ALSO run; that would be two terminal writes.
    assert backend.run.completed == []
    # The envelope's summary becomes the run error when none was supplied, so a
    # terminal row is never left with an empty explanation.
    assert backend.incidents[0]["error"] == "segfault in GDAL"


def test_a_failure_without_a_backend_still_terminalizes() -> None:
    """Falling back rather than dropping the envelope silently.

    The pre-dispatch caller has no backend to record against; a run that cannot
    record its incident must still reach a terminal state.
    """
    backend = _Backend()

    finalize_run(
        run_repo=backend.run,  # type: ignore[arg-type]
        bus=None,
        run_id=RunId(uuid4()),
        status="failed",
        error="spawn failed",
        failure=_envelope(),
        incident_backend=None,
        completed_at=NOW,
    )

    assert len(backend.run.completed) == 1
    assert backend.run.completed[0]["status"] == "failed"


def test_finalization_never_raises_when_the_durable_write_fails() -> None:
    """The caller is already handling a failure; this must not add a second."""

    class _Exploding:
        def complete_run(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("database gone")

    final = finalize_run(
        run_repo=_Exploding(),  # type: ignore[arg-type]
        bus=None,
        run_id=RunId(uuid4()),
        status="succeeded",
        error=None,
        retry_as_failed=True,
    )
    assert final == "failed", "a failed terminal write still leaves the run terminal"


def test_a_landed_first_write_wins_over_the_failed_retry() -> None:
    """The first complete_run can PERSIST and still raise (a failure after the
    UPDATE, e.g. reading RETURNING). The retry then hits the terminal-state
    guard — which used to be the moment a landed success got silently
    corrupted to failed. The row is the record of record: finalize reports
    what it holds."""
    from ghsci.storage.errors import PreconditionFailedError

    class _LandedButRaised:
        def __init__(self) -> None:
            self.status = "pending"

        def complete_run(self, run_id: Any, **kwargs: Any) -> None:
            if self.status == "pending":
                self.status = kwargs["status"]  # the write LANDS...
                raise RuntimeError("connection dropped reading RETURNING")
            raise PreconditionFailedError(
                f"run is already {self.status!r}"
            )  # the guard refuses the different-status retry

        def get(self, run_id: Any) -> Any:
            return SimpleNamespace(status=self.status)

    repo = _LandedButRaised()
    final = finalize_run(
        run_repo=repo,  # type: ignore[arg-type]
        bus=None,
        run_id=RunId(uuid4()),
        status="succeeded",
        error=None,
        retry_as_failed=True,
    )
    assert repo.status == "succeeded", "the landed result is never overwritten"
    assert final == "succeeded", "finalize reports the row, not the retry"
