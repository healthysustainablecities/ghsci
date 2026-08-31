"""Cooperative cancellation for long-running kernels.

Cancellation is polled by the orchestrator *between* tasks, and in-flight
kernels drain to completion (their threads hold the serialization lock and
run native work — they cannot be yanked). At v1 per-task latency that met the
"≤10 s" budget; the accessibility producers broke the premise — a metro-scale
Dijkstra/density pass runs for minutes, so one in-flight kernel could pin a
cancelled run for as long as it pleased (the worker-heartbeat post-mortem's
two-hour wedge is this failure).

The mechanism mirrors ``ghsci.performance``: the orchestrator binds a
should-abort probe to a contextvar around each kernel invocation (the binding
happens inside the pooled callable, so it rides the executor thread), and
shared block-granular iterators call :func:`raise_if_aborted` between blocks.
Kernels stay pure — they never see the probe; only the iteration primitives
they already use consult it. Unbound (direct kernel unit calls, tests) it is
a no-op.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

__all__ = [
    "IndicatorAbortedError",
    "bind_abort_check",
    "raise_if_aborted",
]


class IndicatorAbortedError(Exception):
    """The run was cancelled while this kernel was mid-computation.

    Not a failure: the orchestrator classifies the task ``cancelled`` (no
    failure envelope, no incident), matching what the same cancellation does
    to tasks that had not started yet."""


_ABORT_CHECK: ContextVar[Callable[[], bool] | None] = ContextVar(
    "ghsci_indicator_abort_check", default=None
)


@contextmanager
def bind_abort_check(check: Callable[[], bool]) -> Iterator[None]:
    """Bind ``check`` for the duration of one kernel invocation."""

    token: Token[Callable[[], bool] | None] = _ABORT_CHECK.set(check)
    try:
        yield
    finally:
        _ABORT_CHECK.reset(token)


def raise_if_aborted() -> None:
    """Raise :class:`IndicatorAbortedError` when the bound probe says stop.

    Call this at block granularity — often enough that cancellation lands in
    seconds, coarse enough that the probe (a threading.Event read) never
    shows up in a profile. Unbound → no-op."""

    check = _ABORT_CHECK.get()
    if check is not None and check():
        raise IndicatorAbortedError
