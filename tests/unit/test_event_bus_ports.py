"""The cancellation port (ADR 0007 P0 seam 4; v2 README §11.E).

``OrchestrationEventBus`` answers whether a run has been cancelled. (It once also
published run and task events for an SSE stream that was removed.) A hosted
edition replaces the flag by a ``runs.cancel_requested`` read.

These tests assert the port describes reality. Structural conformance itself is
verified by mypy at the annotated slots in `events.py` and `worker_adapters.py`;
what mypy cannot state is *why* the port has to exist, which is the worker
stand-in below.
"""

from __future__ import annotations

import pytest

from ghsci.orchestration.events import CancellationSignal, OrchestrationEventBus
from ghsci.orchestration.worker_adapters import WorkerEventBus

pytestmark = pytest.mark.unit


def _offers(obj: object, protocol: type) -> bool:
    """Whether ``obj`` provides every member the protocol declares.

    `__protocol_attrs__` keeps the protocol definition as the single source of
    truth, so adding a method to a port cannot leave this test asserting the old
    shape. Deliberately not `isinstance`: that needs `@runtime_checkable`, and
    decorating production types to suit a test is the wrong direction — mypy
    already verifies conformance at the annotated slots in `events.py` and
    `worker_adapters.py`, including signatures, which `isinstance` never checks.
    """
    # `__protocol_attrs__`, not `typing.get_protocol_members`: that helper is
    # 3.13+ while `requires-python` is >=3.12, so importing it fails on the
    # version CI actually runs. Same set of names — it is what the 3.13 helper
    # reads under the hood.
    return all(callable(getattr(obj, m, None)) for m in protocol.__protocol_attrs__)


def test_the_in_process_bus_and_the_worker_stand_in_answer_cancellation() -> None:
    """The worker runs in a separate process and answers cancellation from a
    local flag its SIGTERM handler sets: that is what makes it a legal stand-in
    for the orchestrator's bus."""
    assert _offers(OrchestrationEventBus(), CancellationSignal)
    assert _offers(WorkerEventBus(), CancellationSignal)


def test_cancellation_is_interrogable_state_not_an_event() -> None:
    """Cancellation is polled between tasks, not delivered — which is why it
    survives a mechanism swap (flag here, SIGTERM in the worker, a row read in a
    hosted edition) that pub/sub would not."""
    bus = OrchestrationEventBus()
    run_id = "11111111-1111-1111-1111-111111111111"

    assert bus.is_cancelled(run_id) is False
    bus.request_cancel(run_id)
    assert bus.is_cancelled(run_id) is True
    bus.request_cancel(run_id)  # idempotent
    assert bus.is_cancelled(run_id) is True
    bus.clear_cancellation(run_id)
    assert bus.is_cancelled(run_id) is False
