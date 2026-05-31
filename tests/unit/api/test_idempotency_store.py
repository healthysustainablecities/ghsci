"""Tier 2 — IdempotencyStore semantics: cache, conflict, in-flight, TTL."""

from __future__ import annotations

import pytest

from ghsci.api.idempotency import (
    CachedResponse,
    IdempotencyKeyConflict,
    IdempotencyKeyInFlight,
    IdempotencyStore,
    InvalidIdempotencyKey,
    validate_key,
)


def _store(now: float = 1_000.0) -> IdempotencyStore:
    clock = [now]

    def _now() -> float:
        return clock[0]

    store = IdempotencyStore(_now=_now)

    def advance(seconds: float) -> None:
        clock[0] += seconds

    store.advance = advance  # type: ignore[attr-defined]
    return store


@pytest.mark.unit
def test_validate_key_accepts_uuid_v4_and_v7() -> None:
    validate_key("018f0c1f-7b2c-7c5e-8aaa-1d2c3a4b5c6d")  # v7
    validate_key("c5e3a4d2-7b2c-4c5e-8aaa-1d2c3a4b5c6d")  # v4


@pytest.mark.unit
@pytest.mark.parametrize(
    "key",
    [
        "not-a-uuid",
        "018f0c1f7b2c7c5e8aaa1d2c3a4b5c6d",
        "018f0c1f-7b2c-1c5e-8aaa-1d2c3a4b5c6d",  # v1 — wrong version
    ],
)
def test_validate_key_rejects_bad_inputs(key: str) -> None:
    with pytest.raises(InvalidIdempotencyKey):
        validate_key(key)


@pytest.mark.unit
def test_first_call_returns_none_then_replays_after_store() -> None:
    store = _store()
    key = IdempotencyStore.cache_key("POST", "/x", "k")
    assert store.begin(key, "h1") is None
    store.store(
        key,
        CachedResponse(body=b'{"ok":1}', status=202, headers={"x-test": "1"}),
    )
    cached = store.begin(key, "h1")
    assert cached is not None
    assert cached.body == b'{"ok":1}'
    assert cached.status == 202


@pytest.mark.unit
def test_same_key_different_body_raises_conflict() -> None:
    store = _store()
    key = IdempotencyStore.cache_key("POST", "/x", "k")
    store.begin(key, "h1")
    store.store(key, CachedResponse(body=b"a", status=202, headers={}))
    with pytest.raises(IdempotencyKeyConflict):
        store.begin(key, "h2")


@pytest.mark.unit
def test_in_flight_request_raises_in_flight_conflict() -> None:
    store = _store()
    key = IdempotencyStore.cache_key("POST", "/x", "k")
    store.begin(key, "h1")  # never stored — still in-flight
    with pytest.raises(IdempotencyKeyInFlight) as exc:
        store.begin(key, "h1")
    assert exc.value.context["retry_after_s"] > 0


@pytest.mark.unit
def test_discard_clears_in_flight_reservation() -> None:
    store = _store()
    key = IdempotencyStore.cache_key("POST", "/x", "k")
    store.begin(key, "h1")
    store.discard(key)
    # After discard the slot is fresh again.
    assert store.begin(key, "h1") is None


@pytest.mark.unit
def test_ttl_expiry_evicts_cached_entry() -> None:
    store = _store()
    key = IdempotencyStore.cache_key("POST", "/x", "k")
    store.begin(key, "h1")
    store.store(key, CachedResponse(body=b"a", status=202, headers={}))

    # Within TTL — replay.
    assert store.begin(key, "h1") is not None

    store.advance(store.ttl_s + 1)  # type: ignore[attr-defined]
    # After TTL the entry is purged on next access; same key + same body
    # is treated as a fresh request.
    assert store.begin(key, "h1") is None


@pytest.mark.unit
def test_cache_key_isolates_method_and_path() -> None:
    a = IdempotencyStore.cache_key("POST", "/apply", "k")
    b = IdempotencyStore.cache_key("POST", "/cancel", "k")
    c = IdempotencyStore.cache_key("DELETE", "/apply", "k")
    assert len({a, b, c}) == 3


# ---- F20: stale in-flight reservations are eventually evicted -------------


@pytest.mark.unit
def test_stale_in_flight_entry_is_evicted() -> None:
    """A handler that dies between begin() and store()/discard() leaves an
    in-flight reservation. It must not pin the key forever — after
    ``stale_in_flight_s`` the next begin() reserves afresh (no 409)."""
    from ghsci.api.idempotency import STALE_IN_FLIGHT_S

    store = _store()
    key = IdempotencyStore.cache_key("POST", "/x", "k")
    assert store.begin(key, "bh") is None  # reserve in-flight, then "crash"

    # Before the stale cutoff: still in-flight (retry blocked).
    store.advance(STALE_IN_FLIGHT_S - 1)  # type: ignore[attr-defined]
    with pytest.raises(IdempotencyKeyInFlight):
        store.begin(key, "bh")

    # Past the stale cutoff: the dead reservation is purged, begin() succeeds.
    store.advance(2)  # type: ignore[attr-defined]
    assert store.begin(key, "bh") is None
