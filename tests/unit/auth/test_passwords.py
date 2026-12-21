"""Tier 2 — §4.8 password policy + semaphore-bounded Argon2."""

from __future__ import annotations

import pytest

from ghsci.auth import passwords
from ghsci.auth.errors import PasswordPolicyError, RateLimitedError
from ghsci.auth.passwords import (
    PasswordService,
    hash_token,
    hmac_value,
    new_token,
    validate_new_password,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def service() -> PasswordService:
    # One instance for the module: construction itself runs one Argon2 hash
    # (the dummy credential), which is the expensive part.
    return PasswordService(max_concurrency=2)


# --- policy ----------------------------------------------------------


def test_minimum_is_fifteen_characters() -> None:
    with pytest.raises(PasswordPolicyError, match="15"):
        validate_new_password("short-password")  # 14 chars
    assert validate_new_password("exactly-15-char") == "exactly-15-char"


def test_maximum_is_128_bytes_measured_after_nfc() -> None:
    with pytest.raises(PasswordPolicyError, match="128"):
        validate_new_password("x" * 129)
    assert validate_new_password("x" * 128)


def test_nfc_runs_before_the_bounds() -> None:
    # e + combining acute (2 code points) NFC-composes to é (1 code point).
    # 15 of them: pre-normalization 30 code points, post-normalization 15 —
    # valid only if NFC runs first; and both spellings must land on the SAME
    # normalized value or the user can never log back in.
    decomposed = "e\u0301" * 15
    composed = "\u00e9" * 15
    assert len(decomposed) == 30 and len(composed) == 15
    assert validate_new_password(decomposed) == validate_new_password(composed)


def test_blocklist_check_casefolds() -> None:
    # In the vendored xato-net top-100k and ≥15 chars, in lower case.
    with pytest.raises(PasswordPolicyError, match="commonly used"):
        validate_new_password("Mailcreated5240".upper())


# --- hashing ---------------------------------------------------------


def test_hash_verify_round_trip(service: PasswordService) -> None:
    digest = service.hash("correct horse battery staple")
    assert service.verify(digest, "correct horse battery staple")
    assert not service.verify(digest, "wrong")
    assert not service.needs_rehash(digest)


def test_verify_survives_garbage_hash(service: PasswordService) -> None:
    assert not service.verify("not-an-argon2-hash", "whatever")


def test_dummy_verify_goes_through_the_semaphore() -> None:
    # Exhaust a 1-permit service's semaphore; the dummy must then time out
    # with the same RateLimitedError a real verify would — proving it takes
    # the semaphore (timing-indistinguishable) rather than bypassing it.
    svc = PasswordService(max_concurrency=1)
    assert svc._semaphore.acquire(timeout=1)  # noqa: SLF001 - deliberate exhaustion
    try:
        original = passwords._ACQUIRE_TIMEOUT_S
        passwords._ACQUIRE_TIMEOUT_S = 0.05
        try:
            with pytest.raises(RateLimitedError):
                svc.dummy_verify()
            with pytest.raises(RateLimitedError):
                svc.hash("x" * 20)
        finally:
            passwords._ACQUIRE_TIMEOUT_S = original
    finally:
        svc._semaphore.release()  # noqa: SLF001


# --- token + MAC primitives -----------------------------------------


def test_tokens_are_unique_and_hash_stable() -> None:
    a, b = new_token(), new_token()
    assert a != b
    assert hash_token(a) == hash_token(a)
    assert len(hash_token(a)) == 64


def test_hmac_differs_under_two_secrets() -> None:
    # §4.8: proves the fingerprint is an HMAC, not a bare hash — a bare hash
    # would be identical regardless of secret and invertible over 2^32 IPs.
    assert hmac_value("secret-one", "203.0.113.7") != hmac_value(
        "secret-two", "203.0.113.7"
    )
    assert hmac_value("secret-one", "203.0.113.7") == hmac_value(
        "secret-one", "203.0.113.7"
    )


def test_verify_and_hash_compare_after_nfc(service: PasswordService) -> None:
    # validate_new_password stores the NFC form; a client that composes the
    # same visible password as NFD must still sign in (and re-hash to NFC).
    nfc = "café correct horse battery"
    nfd = "café correct horse battery"
    assert service.verify(service.hash(nfc), nfd)
    assert service.verify(service.hash(nfd), nfc)


def test_half_a_surrogate_pair_is_only_a_wrong_password(
    service: PasswordService,
) -> None:
    # JSON can carry one; UTF-8 cannot, so Argon2 would raise.
    assert not service.verify(service.hash("correct horse battery"), "x\ud800")
    assert validate_new_password("correct horse battery\ud800").endswith("?")
