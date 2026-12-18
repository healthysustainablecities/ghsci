"""In-process rate limiting (21_MULTI_USER.md §4.8, §4.5).

Two limiters, and they are NOT interchangeable. ``LoginRateLimiter`` counts
*failures*; ``RequestRateLimiter`` counts *requests*. Using the first for the
second would be a control that does nothing, because a successful submission
never records a failure — see ``RequestRateLimiter`` below.

--- LoginRateLimiter ---

Two bucket maps — per-account (normalized email) and per-source (client IP)
— **backoff, not lockout**: a hard lockout hands any attacker a DoS against
a named user. Failure counts decay with the window; exceeding the limit
starts exponential backoff; success clears the account bucket.

Both maps are **bounded** (per-key expiry + LRU eviction): the keys are
attacker-controlled strings, so an unbounded dict is a memory DoS. State is
process-local and resets on deploy — acceptable at one worker, and the
multi-worker migration path (a small table in auth.sqlite) is recorded in
the spec.

``reserve()`` is called **before** the Argon2 verify: the attacker pays the
bucket before the server pays the hash.

--- state() ---

Both limiters say where a key stands, as a :class:`QuotaState`, for the
``RateLimit`` and ``RateLimit-Policy`` response fields the API sends. Reading is
not counting: it stores nothing, so a key that was only read cannot fill the map.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ghsci.auth.errors import RateLimitedError

_MAX_KEYS = 10_000
_MAX_BACKOFF_S = 900


@dataclass(frozen=True)
class QuotaState:
    """One key against one quota: ``quota`` per ``window_s`` seconds, of which
    ``remaining`` is left for the next ``reset_s`` seconds."""

    quota: int
    window_s: int
    remaining: int
    reset_s: int


def _seconds(delta: timedelta) -> int:
    """Whole seconds, rounded up, so a reset is never reported early."""
    return max(0, math.ceil(delta.total_seconds()))


@dataclass
class _Bucket:
    window_start: datetime
    failures: int = 0
    backoff_until: datetime | None = None
    backoff_exponent: int = field(default=0)


class LoginRateLimiter:
    """One bucket map. Construct two: keyed by account and by source IP."""

    def __init__(
        self,
        *,
        max_failures: int,
        window_s: int,
        max_keys: int = _MAX_KEYS,
    ) -> None:
        self._max_failures = max_failures
        self._window = timedelta(seconds=window_s)
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = threading.Lock()

    def _bucket(self, key: str, now: datetime) -> _Bucket:
        """Fetch-or-create under the lock, expiring and evicting as we go."""

        bucket = self._buckets.get(key)
        if bucket is not None:
            stale = now - bucket.window_start > self._window and (
                bucket.backoff_until is None or now >= bucket.backoff_until
            )
            if stale:
                del self._buckets[key]
                bucket = None
        if bucket is None:
            bucket = _Bucket(window_start=now)
            self._buckets[key] = bucket
        self._buckets.move_to_end(key)
        while len(self._buckets) > self._max_keys:
            self._buckets.popitem(last=False)
        return bucket

    def reserve(self, key: str, now: datetime) -> None:
        """Gate an attempt. Raises ``RateLimitedError`` when the key is in
        backoff or over the window limit. Call before any expensive work."""

        with self._lock:
            bucket = self._bucket(key, now)
            if bucket.backoff_until is not None and now < bucket.backoff_until:
                retry = int((bucket.backoff_until - now).total_seconds()) + 1
                raise RateLimitedError(retry_after_s=retry)
            if bucket.failures >= self._max_failures:
                # Window exhausted: start (or extend) exponential backoff.
                backoff = min(_MAX_BACKOFF_S, 2**bucket.backoff_exponent * 30)
                bucket.backoff_exponent += 1
                bucket.backoff_until = now + timedelta(seconds=backoff)
                raise RateLimitedError(retry_after_s=backoff)

    def record_failure(self, key: str, now: datetime) -> None:
        with self._lock:
            bucket = self._bucket(key, now)
            bucket.failures += 1

    def record_success(self, key: str) -> None:
        """Successful authentication clears the bucket (§4.8)."""

        with self._lock:
            self._buckets.pop(key, None)

    def state(self, key: str, now: datetime) -> QuotaState:
        """Failures left before backoff, and for how long that count holds.

        In backoff, nothing is left until it lifts; a stale bucket, or none,
        is the whole quota for a whole window.
        """

        window_s = _seconds(self._window)
        whole = QuotaState(self._max_failures, window_s, self._max_failures, window_s)
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                return whole
            if bucket.backoff_until is not None and now < bucket.backoff_until:
                return QuotaState(
                    self._max_failures,
                    window_s,
                    0,
                    _seconds(bucket.backoff_until - now),
                )
            elapsed = now - bucket.window_start
            if elapsed > self._window:
                return whole
            return QuotaState(
                self._max_failures,
                window_s,
                max(0, self._max_failures - bucket.failures),
                _seconds(self._window - elapsed),
            )


@dataclass
class _Counter:
    window_start: datetime
    count: int = 0


class RequestRateLimiter:
    """Counts REQUESTS in a fixed window. For endpoints with no failure signal.

    ``LoginRateLimiter`` cannot serve this purpose and the difference is not
    cosmetic: its ``reserve()`` only raises once ``record_failure()`` has been
    called ``max_failures`` times, and a public form that accepts everything it
    is given never records a failure. Wiring it to the access-request endpoint
    would produce a limiter that never limits — a control that looks present in
    review and does nothing in production.

    **Every** request counts: duplicates of an address already queued, and
    honeypot hits that store nothing. Both cost the server work and both are
    what a flood looks like; excluding them would let an attacker choose the
    cheap path and stay under the limit.

    Bounded the same way its sibling is (per-key window expiry + LRU eviction),
    because the keys are attacker-controlled and an unbounded dict is a memory
    DoS. Process-local, so it resets on deploy and counts per worker. It is the
    only layer: the shipped nginx config has no ``limit_req``
    (``22_PRODUCTION_READINESS.md`` lists an edge limit as a pilot gate).
    """

    def __init__(
        self,
        *,
        max_requests: int,
        window_s: int,
        max_keys: int = _MAX_KEYS,
    ) -> None:
        self._max_requests = max_requests
        self._window = timedelta(seconds=window_s)
        self._max_keys = max_keys
        self._counters: OrderedDict[str, _Counter] = OrderedDict()
        self._lock = threading.Lock()

    def record(self, key: str, now: datetime) -> None:
        """Count one request. Raises ``RateLimitedError`` when over the limit.

        Counts BEFORE deciding, so a caller already over the limit keeps
        extending nothing — the window still rolls, and they are refused for
        the remainder of it rather than earning a longer penalty. Backoff is
        deliberately absent here: unlike a login, there is no account to
        protect from a targeted lockout.
        """

        with self._lock:
            counter = self._counters.get(key)
            if counter is not None and now - counter.window_start >= self._window:
                del self._counters[key]
                counter = None
            if counter is None:
                counter = _Counter(window_start=now)
                self._counters[key] = counter
            self._counters.move_to_end(key)
            while len(self._counters) > self._max_keys:
                self._counters.popitem(last=False)

            counter.count += 1
            if counter.count > self._max_requests:
                remaining = self._window - (now - counter.window_start)
                raise RateLimitedError(
                    retry_after_s=max(1, int(remaining.total_seconds()) + 1)
                )

    def state(self, key: str, now: datetime) -> QuotaState:
        """Requests left in the key's window, and the seconds until it ends."""

        window_s = _seconds(self._window)
        with self._lock:
            counter = self._counters.get(key)
            if counter is None or now - counter.window_start >= self._window:
                return QuotaState(
                    self._max_requests, window_s, self._max_requests, window_s
                )
            return QuotaState(
                self._max_requests,
                window_s,
                max(0, self._max_requests - counter.count),
                _seconds(self._window - (now - counter.window_start)),
            )
