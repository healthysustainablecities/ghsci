"""Retry policy for durable workflow *tasks*: whether to try again, and when.

Pure decisions over a policy and an attempt number (ADR 0003 §18). No clock, no
randomness of its own, no database — both are injected, because a backoff
schedule you cannot make deterministic is a backoff schedule you cannot test.

Retryability is read from the incident the failure already produced
(``incidents.retryable``, set by the diagnostics layer at the ``except`` site
that knows what went wrong), not re-derived here. A second taxonomy would drift
from the first, and the one nearer the failure is the one with the context.

The *schedule* — ``RetryPolicy`` and the capped, full-jitter backoff curve — lives
in ``ghsci.retrying`` and is shared with the in-process waiters (a worker taking a
database lease, publication reclaiming one). What stays here is the part that is
specific to a durable task: consulting the incident, and turning a delay into a
``next_attempt_at`` timestamp the control plane can store.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from ghsci.retrying import RetryPolicy, backoff_delay_seconds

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

    The delay itself is :func:`ghsci.retrying.backoff_delay_seconds` — the same
    capped, full-jitter curve the in-process waiters use. This function only
    anchors it to a timestamp the control plane can persist and sort on.
    """

    delay = backoff_delay_seconds(policy, attempt_number=attempt_number, rand=rand)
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
    # Re-exported, not owned: it is defined in ``ghsci.retrying`` and appears in
    # every signature below, so importing it from here stays correct. New code
    # that only wants the policy should take it from ``ghsci.retrying`` directly.
    "RetryPolicy",
    "deadline_for",
    "has_timed_out",
    "next_attempt_at",
    "should_retry",
]
