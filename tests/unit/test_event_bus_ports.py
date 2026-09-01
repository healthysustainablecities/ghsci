"""The event-bus split (ADR 0007 P0 seam 4; v2 README §11.E).

``OrchestrationEventBus`` bundles three separable responsibilities: publishing
events, handing out per-subscriber queues, and answering whether a run has been
cancelled. They are split because the two implementations that already exist do
NOT offer the same set — and because a hosted edition replaces them by different
mechanisms (a stream tailer for events, a `runs.cancel_requested` read for
cancellation).

These tests assert the ports describe reality. Structural conformance itself is
verified by mypy at the annotated slots in `events.py` and `worker_adapters.py`;
what mypy cannot state is *why* the split has to exist, which is the worker
stand-in below.
"""

from __future__ import annotations

import pytest

from ghsci.orchestration.events import (
    CancellationSignal,
    EventPublisher,
    EventSubscriptions,
    OrchestrationEventBus,
    OrchestratorBus,
)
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


def test_the_in_process_bus_offers_all_three_capabilities() -> None:
    bus = OrchestrationEventBus()
    assert _offers(bus, EventPublisher)
    assert _offers(bus, EventSubscriptions)
    assert _offers(bus, CancellationSignal)


def test_the_worker_stand_in_publishes_and_cancels_but_cannot_subscribe() -> None:
    """THE reason the bus is three ports and not one.

    The worker runs in a separate process: it publishes (as a no-op, because the
    API reconstructs events from write records) and answers cancellation (a local
    flag its SIGTERM handler sets), but it has no subscribers and no event loop to
    give them. A single fat interface could not describe it — which is why passing
    it to the orchestrator needed a `# type: ignore[arg-type]` until this split.
    """
    worker_bus = WorkerEventBus()

    assert _offers(worker_bus, EventPublisher)
    assert _offers(worker_bus, CancellationSignal)
    assert not _offers(worker_bus, EventSubscriptions)


def test_both_satisfy_what_the_execution_side_actually_needs() -> None:
    """The orchestrator and the run finaliser publish and observe cancellation;
    neither ever subscribes. `OrchestratorBus` is that narrower need, and it is
    what makes the worker's substitution legal rather than suppressed."""
    assert _offers(OrchestrationEventBus(), OrchestratorBus)
    assert _offers(WorkerEventBus(), OrchestratorBus)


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
