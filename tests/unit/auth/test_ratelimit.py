"""Tier 2 — §4.8 login rate limiting: backoff-not-lockout, bounded maps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ghsci.auth.errors import RateLimitedError
from ghsci.auth.ratelimit import LoginRateLimiter, QuotaState, RequestRateLimiter

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)


def test_backs_off_after_the_limit_and_clears_on_success() -> None:
    limiter = LoginRateLimiter(max_failures=3, window_s=900)
    for _ in range(3):
        limiter.reserve("a@x.it", _T0)
        limiter.record_failure("a@x.it", _T0)
    with pytest.raises(RateLimitedError) as excinfo:
        limiter.reserve("a@x.it", _T0)
    assert excinfo.value.retry_after_s > 0

    # Success clears the bucket entirely — the very next attempt is free.
    limiter.record_success("a@x.it")
    limiter.reserve("a@x.it", _T0)


def test_backoff_grows_exponentially() -> None:
    limiter = LoginRateLimiter(max_failures=1, window_s=900)
    limiter.record_failure("k", _T0)
    delays = []
    now = _T0
    for _ in range(3):
        with pytest.raises(RateLimitedError) as excinfo:
            limiter.reserve("k", now)
        delays.append(excinfo.value.retry_after_s)
        # Jump past the backoff so the next reserve hits the counter again.
        now = now + timedelta(seconds=excinfo.value.retry_after_s + 1)
    assert delays[0] < delays[1] < delays[2]


def test_window_expiry_forgives_old_failures() -> None:
    limiter = LoginRateLimiter(max_failures=2, window_s=60)
    limiter.record_failure("k", _T0)
    limiter.record_failure("k", _T0)
    later = _T0 + timedelta(seconds=120)
    limiter.reserve("k", later)  # stale bucket dropped, no raise


def test_map_is_bounded_with_lru_eviction() -> None:
    limiter = LoginRateLimiter(max_failures=3, window_s=900, max_keys=100)
    for i in range(500):
        limiter.record_failure(f"attacker-{i}@x.it", _T0)
    # §4.8: attacker-controlled keys must not grow memory without limit.
    assert len(limiter._buckets) <= 100


def test_distinct_keys_do_not_interfere() -> None:
    limiter = LoginRateLimiter(max_failures=1, window_s=900)
    limiter.record_failure("noisy", _T0)
    with pytest.raises(RateLimitedError):
        limiter.reserve("noisy", _T0)
    limiter.reserve("quiet", _T0)


# --- where a key stands (the RateLimit fields read this) ----------------------


def test_a_fresh_key_has_the_whole_quota_and_reading_it_stores_nothing() -> None:
    limiter = LoginRateLimiter(max_failures=3, window_s=900)
    assert limiter.state("k", _T0) == QuotaState(
        quota=3, window_s=900, remaining=3, reset_s=900
    )
    # Reading is not counting: an attacker's keys must not fill the map.
    assert not limiter._buckets


def test_failures_spend_the_quota_and_the_window_runs_down() -> None:
    limiter = LoginRateLimiter(max_failures=3, window_s=900)
    limiter.record_failure("k", _T0)
    limiter.record_failure("k", _T0)
    state = limiter.state("k", _T0 + timedelta(seconds=100))
    assert (state.remaining, state.reset_s) == (1, 800)


def test_backoff_reports_nothing_left_until_it_lifts() -> None:
    limiter = LoginRateLimiter(max_failures=1, window_s=900)
    limiter.record_failure("k", _T0)
    with pytest.raises(RateLimitedError) as excinfo:
        limiter.reserve("k", _T0)
    state = limiter.state("k", _T0)
    assert state.remaining == 0
    assert state.reset_s == excinfo.value.retry_after_s


def test_success_restores_the_whole_quota() -> None:
    limiter = LoginRateLimiter(max_failures=3, window_s=900)
    limiter.record_failure("k", _T0)
    limiter.record_success("k")
    assert limiter.state("k", _T0).remaining == 3


def test_requests_spend_a_request_quota() -> None:
    limiter = RequestRateLimiter(max_requests=2, window_s=60)
    assert limiter.state("k", _T0) == QuotaState(
        quota=2, window_s=60, remaining=2, reset_s=60
    )
    limiter.record("k", _T0)
    assert limiter.state("k", _T0 + timedelta(seconds=15)) == QuotaState(
        quota=2, window_s=60, remaining=1, reset_s=45
    )
    limiter.record("k", _T0)
    with pytest.raises(RateLimitedError) as excinfo:
        limiter.record("k", _T0 + timedelta(seconds=15))
    refused = limiter.state("k", _T0 + timedelta(seconds=15))
    assert refused.remaining == 0
    # Retry-After never points earlier than the end of the reported window.
    assert excinfo.value.retry_after_s >= refused.reset_s
    assert limiter.state("k", _T0 + timedelta(seconds=60)).remaining == 2
    assert len(limiter._counters) == 1
