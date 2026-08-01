"""``Idempotency-Key`` cache (per ``17_API_DESIGN.md``).

IETF ``draft-ietf-httpapi-idempotency-key-header`` (Stripe pattern).
For each ``Idempotency-Key`` header the server caches the resulting
response for 24 hours and:

- Returns the cached body on retry with the same body (happy path).
- Returns ``409 idempotency_key_conflict`` if the body changed.
- Returns ``409 idempotency_key_in_flight`` if the original request is
  still executing (``Retry-After`` set).

Single-process in-memory store in v1; M6 may swap. Cache key is
``sha256(method + path + key)`` so the same client-supplied key for
``POST /data-preparation/run`` and ``POST /cancel`` do not collide.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from ghsci._hashing import tagged_digest

DEFAULT_TTL_S = 24 * 60 * 60
IN_FLIGHT_RETRY_AFTER_S = 5
# Backstop eviction for in-flight reservations stranded by a handler crash
# (1 hour — orders of magnitude longer than the synchronous handler, which
# only opens the run and returns).
STALE_IN_FLIGHT_S = 60 * 60

# UUIDv4 or v7 per the spec recommendation.
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


# --- Typed errors mapped to problem+json by the central handler ------


class IdempotencyError(Exception):
    code: str = "idempotency_error"
    status: int = 400

    def __init__(self, message: str, *, context: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.context = context or {}


class InvalidIdempotencyKey(IdempotencyError):
    code = "invalid_idempotency_key"
    status = 400


class IdempotencyKeyConflict(IdempotencyError):
    code = "idempotency_key_conflict"
    status = 409


class IdempotencyKeyInFlight(IdempotencyError):
    code = "idempotency_key_in_flight"
    status = 409


# --- Store ----------------------------------------------------------


@dataclass
class CachedResponse:
    body: bytes
    status: int
    headers: dict[str, str]


@dataclass
class _Entry:
    body_hash: str
    created_at: float
    in_flight: bool = True
    response: CachedResponse | None = None


@dataclass
class IdempotencyStore:
    ttl_s: int = DEFAULT_TTL_S
    # In-flight entries are normally cleared by store()/discard() when the
    # handler finishes. If a handler dies between begin() and either (a crash
    # the outer except can't catch), the in-flight reservation would pin the
    # key forever — every retry then gets 409 in-flight. Evict in-flight
    # entries older than this as a backstop (far longer than any real handler,
    # which only prepares the run and returns).
    stale_in_flight_s: int = STALE_IN_FLIGHT_S
    _entries: dict[str, _Entry] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _now: Callable[[], float] = time.time

    @staticmethod
    def cache_key(method: str, path: str, idempotency_key: str) -> str:
        # Tuple-hash (not "|".join) so a client-supplied Idempotency-Key
        # containing "|" can't collide with a different method/path split.
        return tagged_digest("idempotency", method.upper(), path, idempotency_key)

    def _purge_expired_locked(self) -> None:
        now = self._now()
        completed_cutoff = now - self.ttl_s
        in_flight_cutoff = now - self.stale_in_flight_s
        for key in [
            k
            for k, e in self._entries.items()
            if (e.created_at < completed_cutoff if not e.in_flight else False)
            or (e.created_at < in_flight_cutoff if e.in_flight else False)
        ]:
            del self._entries[key]

    def begin(self, cache_key: str, body_hash: str) -> CachedResponse | None:
        """Reserve an in-flight slot or return the cached response to replay."""

        with self._lock:
            self._purge_expired_locked()
            existing = self._entries.get(cache_key)
            if existing is None:
                self._entries[cache_key] = _Entry(
                    body_hash=body_hash, created_at=self._now()
                )
                return None
            if existing.body_hash != body_hash:
                raise IdempotencyKeyConflict(
                    "Idempotency-Key reused with a different request body"
                )
            if existing.in_flight:
                raise IdempotencyKeyInFlight(
                    "original request is still executing",
                    context={"retry_after_s": IN_FLIGHT_RETRY_AFTER_S},
                )
            assert existing.response is not None
            return existing.response

    def store(self, cache_key: str, response: CachedResponse) -> None:
        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is None:  # pragma: no cover — begin() pre-allocates
                return
            entry.response = response
            entry.in_flight = False
            entry.created_at = self._now()

    def discard(self, cache_key: str) -> None:
        """Roll back an in-flight reservation when the handler raises."""

        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is not None and entry.in_flight:
                del self._entries[cache_key]


def validate_key(value: str) -> None:
    if not _UUID_RE.fullmatch(value):
        raise InvalidIdempotencyKey(
            "Idempotency-Key must be a UUIDv4 or v7 (per RFC 9562)"
        )


def get_store(request: Request) -> IdempotencyStore:
    store: IdempotencyStore | None = getattr(
        request.app.state, "idempotency_store", None
    )
    if store is None:
        store = IdempotencyStore()
        request.app.state.idempotency_store = store
    return store
