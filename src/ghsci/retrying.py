"""Bounded synchronous retry with capped, jittered exponential backoff.

The one implementation of "wait a bit and try again" for transient failures. It
lives at the top level, beside ``diagnostics`` and ``redaction``, because both
``storage`` and ``orchestration`` need it and ``storage`` may not import
``ghsci.workflow`` (see the import layering in ``pyproject.toml``).

The callers: the apply worker acquiring the per-project database
(``storage/duckdb/worker_storage``), phase publication reclaiming it
(``workflow/engine``), the resumable OSM extract download
(``loaders/builtins/osm``), and the Nominatim client
(``geocoding/nominatim``, whose ``Retry-After`` handling is what
``min_delay_from`` exists for). They wait out different transients, but the
shape of "wait a bit and try again" is the same — and before this was shared,
the network callers had each hand-rolled their own drift-prone copy (one
jittered, one didn't).

``sleep`` and ``rand`` are injected, following ``workflow/retry``: a backoff
schedule you cannot make deterministic is a backoff schedule you cannot test.

This module decides *when* to try again. Whether a given failure is retryable at
all is decided at the ``except`` site that knows what went wrong, and passed in as
``retry_on``; ``workflow/retry`` covers the separate question of whether a durable
workflow *task* gets another attempt.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

__all__ = [
    "RetryPolicy",
    "backoff_delay_seconds",
    "retry_transient",
]


@dataclass(frozen=True)
class RetryPolicy:
    """How many times, how long between, and how long any one attempt may take."""

    max_attempts: int = 3
    initial_delay_seconds: float = 2.0
    backoff_multiplier: float = 2.0
    maximum_delay_seconds: float = 60.0
    jitter: bool = True
    timeout_seconds: float = 1800.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.initial_delay_seconds < 0:
            raise ValueError("initial_delay_seconds must not be negative")
        if self.backoff_multiplier < 1:
            # Below 1 the delay shrinks with each failure, which turns a
            # struggling dependency into a tighter and tighter loop.
            raise ValueError("backoff_multiplier must be at least 1")


def backoff_delay_seconds(
    policy: RetryPolicy,
    *,
    attempt_number: int,
    rand: random.Random | None = None,
) -> float:
    """How long to wait after ``attempt_number`` failed.

    Exponential backoff, capped, with optional full jitter. Full jitter — a
    uniform draw from ``[0, delay]`` rather than a wobble around it — because the
    point is to break up simultaneous retries, and several waiters that all back
    off by *almost* the same amount still arrive together.
    """

    delay = min(
        policy.initial_delay_seconds
        * (policy.backoff_multiplier ** max(0, attempt_number - 1)),
        policy.maximum_delay_seconds,
    )
    if policy.jitter and delay > 0:
        delay = (rand or random).uniform(0.0, delay)
    return delay


def retry_transient[T](
    operation: Callable[[], T],
    *,
    policy: RetryPolicy,
    retry_on: type[BaseException] | tuple[type[BaseException], ...],
    on_retry: Callable[[int, BaseException, float], None] | None = None,
    min_delay_from: Callable[[BaseException], float | None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rand: random.Random | None = None,
) -> T:
    """Call ``operation`` until it succeeds, up to ``policy.max_attempts``.

    Only ``retry_on`` is retried; everything else propagates immediately, because
    a bounded wait for a deterministic failure is just a slower way to fail.

    When the attempts are exhausted the **last** exception is re-raised unchanged
    — not wrapped. Callers already catch these types (``except DbLockedError``),
    and their handlers must keep working whether the retry helper is in the path
    or not.

    ``on_retry(attempt_number, exc, delay)`` is invoked before each sleep, for the
    caller's own structured logging. It is not called after the final failure:
    that one is not a retry, it is the result.

    ``min_delay_from(exc)`` supplies a per-failure floor on the next delay —
    an HTTP ``Retry-After`` is the motivating case: the server named a wait,
    so backing off *less* than that is asking to be refused again. The floor
    is applied after jitter (a floor that jitter can undercut is not a floor)
    and is NOT capped by ``maximum_delay_seconds`` — the policy caps what we
    choose, not what the server demands. ``None`` (or a callable returning
    ``None``) leaves the computed delay unchanged.
    """

    for attempt in range(1, policy.max_attempts + 1):
        try:
            return operation()
        except retry_on as exc:
            if attempt == policy.max_attempts:
                raise
            delay = backoff_delay_seconds(policy, attempt_number=attempt, rand=rand)
            if min_delay_from is not None:
                floor = min_delay_from(exc)
                if floor is not None:
                    delay = max(delay, floor)
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            sleep(delay)
    # Unreachable: the loop either returns, or re-raises on the final attempt.
    # `max_attempts >= 1` is enforced by RetryPolicy, so the body always runs.
    raise AssertionError("retry_transient exhausted its loop without returning")
