"""In-process login rate limiting (21_MULTI_USER.md §4.8).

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
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ghsci.auth.errors import RateLimitedError

_MAX_KEYS = 10_000
_MAX_BACKOFF_S = 900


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

    def snapshot_size(self) -> int:
        """For tests and diagnostics only."""

        with self._lock:
            return len(self._buckets)
