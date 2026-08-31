"""The shared bounded-retry helper.

Every assertion here runs with an injected clock and an injected ``Random``, so
the suite never actually sleeps and the jitter is reproducible. That is the whole
argument for injecting them: a backoff schedule you cannot make deterministic is
one you can only test by waiting for it.
"""

from __future__ import annotations

import random

import pytest

from ghsci.retrying import RetryPolicy, backoff_delay_seconds, retry_transient

pytestmark = pytest.mark.unit

NO_JITTER = RetryPolicy(
    max_attempts=5,
    initial_delay_seconds=1.0,
    backoff_multiplier=2.0,
    maximum_delay_seconds=8.0,
    jitter=False,
)


class Boom(Exception):
    pass


class Other(Exception):
    pass


class TestBackoffDelay:
    def test_grows_exponentially_then_stops_at_the_cap(self) -> None:
        delays = [
            backoff_delay_seconds(NO_JITTER, attempt_number=n) for n in range(1, 7)
        ]
        assert delays == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]

    def test_full_jitter_draws_from_zero_to_the_delay(self) -> None:
        # Full jitter, not a wobble around the delay: the point is to break up
        # simultaneous retries, and waiters that all back off by *almost* the
        # same amount still arrive together.
        policy = RetryPolicy(
            initial_delay_seconds=4.0, backoff_multiplier=1.0, jitter=True
        )
        drawn = [
            backoff_delay_seconds(policy, attempt_number=1, rand=random.Random(seed))
            for seed in range(50)
        ]
        assert all(0.0 <= d <= 4.0 for d in drawn)
        assert min(drawn) < 1.0  # genuinely reaches down toward zero
        assert len(set(drawn)) > 1  # and is not a constant

    def test_is_reproducible_for_a_given_seed(self) -> None:
        policy = RetryPolicy(initial_delay_seconds=3.0, jitter=True)
        first = backoff_delay_seconds(policy, attempt_number=2, rand=random.Random(7))
        second = backoff_delay_seconds(policy, attempt_number=2, rand=random.Random(7))
        assert first == second

    def test_a_shrinking_backoff_is_refused_at_construction(self) -> None:
        # Below 1 the delay shrinks with each failure, turning a struggling
        # dependency into a tighter and tighter loop.
        with pytest.raises(ValueError, match="backoff_multiplier"):
            RetryPolicy(backoff_multiplier=0.5)


class TestRetryTransient:
    def test_returns_the_first_success_without_sleeping(self) -> None:
        slept: list[float] = []
        assert (
            retry_transient(
                lambda: "ok",
                policy=NO_JITTER,
                retry_on=Boom,
                sleep=slept.append,
            )
            == "ok"
        )
        assert slept == []

    def test_retries_until_it_succeeds(self) -> None:
        attempts = {"n": 0}
        slept: list[float] = []

        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise Boom("not yet")
            return "ok"

        assert (
            retry_transient(flaky, policy=NO_JITTER, retry_on=Boom, sleep=slept.append)
            == "ok"
        )
        assert attempts["n"] == 3
        assert slept == [1.0, 2.0]

    def test_gives_up_after_max_attempts_and_re_raises_the_original(self) -> None:
        # Re-raised unchanged, not wrapped: callers already write
        # `except DbLockedError`, and their handlers must keep working whether or
        # not the retry helper sits in the path.
        attempts = {"n": 0}

        def always() -> str:
            attempts["n"] += 1
            raise Boom("still locked")

        with pytest.raises(Boom, match="still locked"):
            retry_transient(
                always, policy=NO_JITTER, retry_on=Boom, sleep=lambda _: None
            )
        assert attempts["n"] == NO_JITTER.max_attempts

    def test_does_not_retry_an_unlisted_exception(self) -> None:
        # A bounded wait for a deterministic failure is just a slower way to fail.
        attempts = {"n": 0}
        slept: list[float] = []

        def wrong() -> str:
            attempts["n"] += 1
            raise Other("deterministic")

        with pytest.raises(Other):
            retry_transient(wrong, policy=NO_JITTER, retry_on=Boom, sleep=slept.append)
        assert attempts["n"] == 1
        assert slept == []

    def test_on_retry_sees_each_wait_but_not_the_final_failure(self) -> None:
        # The last exception is the result, not a retry — reporting it as one
        # would overstate how long we actually waited.
        seen: list[tuple[int, str, float]] = []

        def always() -> str:
            raise Boom("locked")

        policy = RetryPolicy(
            max_attempts=3,
            initial_delay_seconds=1.0,
            backoff_multiplier=2.0,
            jitter=False,
        )
        with pytest.raises(Boom):
            retry_transient(
                always,
                policy=policy,
                retry_on=Boom,
                on_retry=lambda n, exc, delay: seen.append((n, str(exc), delay)),
                sleep=lambda _: None,
            )
        assert seen == [(1, "locked", 1.0), (2, "locked", 2.0)]

    def test_a_single_attempt_policy_never_sleeps(self) -> None:
        slept: list[float] = []
        with pytest.raises(Boom):
            retry_transient(
                lambda: (_ for _ in ()).throw(Boom()),
                policy=RetryPolicy(max_attempts=1),
                retry_on=Boom,
                sleep=slept.append,
            )
        assert slept == []

    def test_accepts_a_tuple_of_retryable_types(self) -> None:
        attempts = {"n": 0}

        def alternating() -> str:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise Boom
            if attempts["n"] == 2:
                raise Other
            return "ok"

        assert (
            retry_transient(
                alternating,
                policy=NO_JITTER,
                retry_on=(Boom, Other),
                sleep=lambda _: None,
            )
            == "ok"
        )
        assert attempts["n"] == 3


class TestMinDelayFrom:
    """The per-failure delay floor (`min_delay_from`) — HTTP `Retry-After`'s
    seat at the table: the server named a wait, so backing off less than that
    is asking to be refused again."""

    def test_the_floor_lifts_a_smaller_computed_delay(self) -> None:
        attempts = {"n": 0}
        slept: list[float] = []

        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise Boom("throttled")
            return "ok"

        assert (
            retry_transient(
                flaky,
                policy=NO_JITTER,  # would sleep [1.0, 2.0]
                retry_on=Boom,
                min_delay_from=lambda _exc: 5.0,
                sleep=slept.append,
            )
            == "ok"
        )
        assert slept == [5.0, 5.0]

    def test_a_none_floor_leaves_the_schedule_alone(self) -> None:
        attempts = {"n": 0}
        slept: list[float] = []

        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise Boom("later")
            return "ok"

        retry_transient(
            flaky,
            policy=NO_JITTER,
            retry_on=Boom,
            min_delay_from=lambda _exc: None,
            sleep=slept.append,
        )
        assert slept == [1.0, 2.0]

    def test_the_floor_is_not_capped_by_the_policy_maximum(self) -> None:
        # The policy caps what we choose; it must not cap what the server
        # demanded.
        attempts = {"n": 0}
        slept: list[float] = []

        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 2:
                raise Boom("busy")
            return "ok"

        retry_transient(
            flaky,
            policy=NO_JITTER,  # maximum_delay_seconds well below 120
            retry_on=Boom,
            min_delay_from=lambda _exc: 120.0,
            sleep=slept.append,
        )
        assert slept == [120.0]
