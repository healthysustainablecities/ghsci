"""Retry policy: whether to try again, and when.

Pure decisions over a policy and an attempt number (ADR 0003 §18). No clock, no
randomness of its own, no database — both are injected, because a backoff
schedule you cannot make deterministic is a backoff schedule you cannot test.

Retryability is read from the incident the failure already produced
(``incidents.retryable``, set by the diagnostics layer at the ``except`` site
that knows what went wrong), not re-derived here. A second taxonomy would drift
from the first, and the one nearer the failure is the one with the context.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta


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


# The default for anything that touches the network or a subprocess. A phase
# takes ~15 minutes, so the timeout is generous by design: cutting a loader off
# mid-download costs far more than waiting out a slow one.
DEFAULT_POLICY = RetryPolicy()

# Nothing retries by itself unless the incident says the failure was transient.
# The conservative direction matters: retrying a deterministic failure burns
# three attempts and ~45 minutes to reach the same answer.
_DEFAULT_RETRYABLE = False


def should_retry(
    policy: RetryPolicy, *, attempt_number: int, retryable: bool | None
) -> bool:
    """Whether a task that just failed on ``attempt_number`` gets another go.

    ``retryable`` is the incident's verdict; ``None`` means no incident was
    recorded, which is treated as not retryable rather than as permission.
    """

    if not (retryable if retryable is not None else _DEFAULT_RETRYABLE):
        return False
    return attempt_number < policy.max_attempts


def next_attempt_at(
    policy: RetryPolicy,
    *,
    attempt_number: int,
    now: datetime,
    rand: random.Random | None = None,
) -> datetime:
    """When the retry after ``attempt_number`` becomes due.

    Exponential backoff, capped, with optional full jitter. Full jitter — a
    uniform draw from ``[0, delay]`` rather than a wobble around it — because
    the point is to break up simultaneous retries, and several workers that all
    back off by *almost* the same amount still arrive together.
    """

    delay = min(
        policy.initial_delay_seconds
        * (policy.backoff_multiplier ** max(0, attempt_number - 1)),
        policy.maximum_delay_seconds,
    )
    if policy.jitter and delay > 0:
        delay = (rand or random).uniform(0.0, delay)
    return now + timedelta(seconds=delay)


def deadline_for(policy: RetryPolicy, *, started_at: datetime) -> datetime:
    """When an in-flight attempt has run too long."""

    return started_at + timedelta(seconds=policy.timeout_seconds)


def has_timed_out(
    policy: RetryPolicy, *, started_at: datetime | None, now: datetime
) -> bool:
    """Whether an attempt started at ``started_at`` is overdue.

    An attempt with no start time is never overdue: it was claimed but never
    reported running, and the boot-id sweep is what recovers those. Timing out
    on a missing timestamp would race that sweep for the same rows.
    """

    if started_at is None:
        return False
    return now >= deadline_for(policy, started_at=started_at)


__all__ = [
    "DEFAULT_POLICY",
    "RetryPolicy",
    "deadline_for",
    "has_timed_out",
    "next_attempt_at",
    "should_retry",
]
