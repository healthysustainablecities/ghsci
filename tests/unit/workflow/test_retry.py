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


# --- Whether ----------------------------------------------------------


@pytest.mark.parametrize(
    ("max_attempts", "attempt", "retryable", "expected"),
    [
        (3, 2, True, True),
        (3, 3, True, False),  # exhausted at the limit
        (1, 1, True, False),
        (3, 1, False, False),  # a deterministic failure reaches the same answer
        (3, 1, None, False),  # absence of a verdict is not permission
    ],
)
def test_only_a_transient_failure_with_attempts_left_retries(
    max_attempts: int, attempt: int, retryable: bool | None, expected: bool
) -> None:
    policy = RetryPolicy(max_attempts=max_attempts)
    assert should_retry(policy, attempt_number=attempt, retryable=retryable) is expected


# --- When -------------------------------------------------------------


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


@pytest.mark.parametrize(
    ("field", "value"),
    [
        # Below 1 the delay shrinks with each failure: a tighter and tighter loop.
        ("backoff_multiplier", 0.5),
        ("max_attempts", 0),
        ("initial_delay_seconds", -1),
    ],
)
def test_a_senseless_policy_is_rejected(field: str, value: float) -> None:
    with pytest.raises(ValueError, match=field):
        RetryPolicy(**{field: value})  # type: ignore[arg-type]


class _FixedRandom(random.Random):
    """Returns a fixed point of the requested interval."""

    def __init__(self, fraction: float) -> None:
        super().__init__()
        self._fraction = fraction

    def uniform(self, a: float, b: float) -> float:
        return a + (b - a) * self._fraction
