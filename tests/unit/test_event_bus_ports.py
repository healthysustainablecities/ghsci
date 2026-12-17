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

from ghsci.orchestration.events import OrchestrationEventBus

pytestmark = pytest.mark.unit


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
