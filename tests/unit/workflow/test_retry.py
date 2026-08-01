"""Tier 2 — retry decisions.

Pure functions, so the backoff schedule is checked exactly rather than
approximately. Randomness is injected for the same reason: a jitter you cannot
pin is a jitter you cannot assert on.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from ghsci.workflow.retry import (
    DEFAULT_POLICY,
    RetryPolicy,
    deadline_for,
    has_timed_out,
    next_attempt_at,
    should_retry,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
NO_JITTER = RetryPolicy(jitter=False)


# --- Whether ----------------------------------------------------------


def test_a_transient_failure_retries() -> None:
    assert should_retry(NO_JITTER, attempt_number=1, retryable=True)


def test_a_permanent_failure_does_not() -> None:
    """Retrying a deterministic failure burns three attempts to reach the same
    answer, and each one is ~15 minutes of work."""
    assert not should_retry(NO_JITTER, attempt_number=1, retryable=False)


def test_no_incident_is_treated_as_not_retryable() -> None:
    """The conservative direction. Absence of a verdict is not permission."""
    assert not should_retry(NO_JITTER, attempt_number=1, retryable=None)


def test_attempts_are_exhausted_at_the_limit() -> None:
    assert should_retry(NO_JITTER, attempt_number=2, retryable=True)
    assert not should_retry(NO_JITTER, attempt_number=3, retryable=True)


def test_a_single_attempt_policy_never_retries() -> None:
    once = RetryPolicy(max_attempts=1)
    assert not should_retry(once, attempt_number=1, retryable=True)


# --- When -------------------------------------------------------------


def test_backoff_is_exponential() -> None:
    delays = [
        (next_attempt_at(NO_JITTER, attempt_number=n, now=NOW) - NOW).total_seconds()
        for n in (1, 2, 3)
    ]
    assert delays == [2.0, 4.0, 8.0]


def test_backoff_is_capped() -> None:
    """Unbounded doubling reaches hours, and a phase that could have recovered
    sits idle instead."""
    capped = RetryPolicy(jitter=False, maximum_delay_seconds=5.0)
    delay = next_attempt_at(capped, attempt_number=10, now=NOW) - NOW
    assert delay == timedelta(seconds=5)


def test_jitter_draws_from_the_whole_interval() -> None:
    """Full jitter, not a wobble around the delay.

    The point is to break up simultaneous retries; several workers that all
    back off by almost the same amount still arrive together.
    """
    # The interval is [0, the delay this attempt would have without jitter] —
    # which at attempt 5 is 2 x 2^4 = 32s, still under the 60s cap.
    undelayed = RetryPolicy(jitter=False)
    ceiling = (
        next_attempt_at(undelayed, attempt_number=5, now=NOW) - NOW
    ).total_seconds()

    low = next_attempt_at(
        DEFAULT_POLICY, attempt_number=5, now=NOW, rand=_FixedRandom(0.0)
    )
    high = next_attempt_at(
        DEFAULT_POLICY, attempt_number=5, now=NOW, rand=_FixedRandom(1.0)
    )

    assert ceiling == 32.0
    assert low == NOW, "the bottom of the interval is zero delay"
    assert (high - NOW).total_seconds() == ceiling


def test_jitter_respects_the_cap() -> None:
    """Once the cap binds, it is the cap that bounds the draw."""
    high = next_attempt_at(
        DEFAULT_POLICY, attempt_number=99, now=NOW, rand=_FixedRandom(1.0)
    )
    assert (high - NOW).total_seconds() == DEFAULT_POLICY.maximum_delay_seconds


def test_jitter_never_schedules_in_the_past() -> None:
    rand = random.Random(1234)
    for attempt in range(1, 6):
        assert (
            next_attempt_at(DEFAULT_POLICY, attempt_number=attempt, now=NOW, rand=rand)
            >= NOW
        )


# --- Timeouts ---------------------------------------------------------


def test_an_attempt_is_overdue_after_its_deadline() -> None:
    started = NOW
    policy = RetryPolicy(timeout_seconds=60)
    assert not has_timed_out(policy, started_at=started, now=NOW)
    assert has_timed_out(policy, started_at=started, now=NOW + timedelta(seconds=61))


def test_an_attempt_that_never_started_is_never_overdue() -> None:
    """It was claimed but never reported running.

    The boot-id sweep recovers those; timing out on a missing timestamp would
    race that sweep for the same rows.
    """
    assert not has_timed_out(
        DEFAULT_POLICY, started_at=None, now=NOW + timedelta(days=1)
    )


def test_the_default_timeout_outlasts_a_real_phase() -> None:
    """A phase takes ~15 minutes. Cutting a loader off mid-download costs more
    than waiting out a slow one."""
    assert DEFAULT_POLICY.timeout_seconds >= 15 * 60
    assert deadline_for(DEFAULT_POLICY, started_at=NOW) > NOW + timedelta(minutes=15)


# --- Policy validation ------------------------------------------------


def test_a_shrinking_backoff_is_rejected() -> None:
    """Below 1 the delay shrinks with each failure, turning a struggling
    dependency into a tighter and tighter loop."""
    with pytest.raises(ValueError, match="backoff_multiplier"):
        RetryPolicy(backoff_multiplier=0.5)


def test_zero_attempts_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        RetryPolicy(max_attempts=0)


def test_a_negative_delay_is_rejected() -> None:
    with pytest.raises(ValueError, match="initial_delay_seconds"):
        RetryPolicy(initial_delay_seconds=-1)


class _FixedRandom(random.Random):
    """Returns a fixed point of the requested interval."""

    def __init__(self, fraction: float) -> None:
        super().__init__()
        self._fraction = fraction

    def uniform(self, a: float, b: float) -> float:
        return a + (b - a) * self._fraction
