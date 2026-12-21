"""Password hashing, policy, and token primitives (21_MULTI_USER.md §4.8).

Argon2id at OWASP's published web-application profile. Every hash and verify
— **including the dummy verify** — runs behind one process-wide bounded
semaphore: each verify costs ~46 MiB, so unbounded concurrency is an OOM,
and a dummy that skipped the semaphore would be timing-distinguishable from
a real verify, resurrecting the enumeration oracle the dummy exists to
close.

Policy order is fixed: NFC normalization **first**, then the 15-character
minimum, then the 128-byte cap, then the blocklist. Normalizing after
measuring would let two encodings of the same password disagree about
validity.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import unicodedata
from functools import lru_cache
from importlib import resources

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from ghsci.auth.errors import PasswordPolicyError, RateLimitedError

# OWASP Password Storage Cheat Sheet, first recommended Argon2id profile.
_ARGON2_MEMORY_KIB = 47104
_ARGON2_TIME_COST = 1
_ARGON2_PARALLELISM = 1

MIN_PASSWORD_CHARS = 15
MAX_PASSWORD_BYTES = 128

#: Semaphore acquisition budget. Waiting longer than this means the box is
#: saturated with hashing; the caller gets a retryable error, not a queue.
_ACQUIRE_TIMEOUT_S = 5.0


@lru_cache(maxsize=1)
def _blocklist() -> frozenset[str]:
    """The vendored §4.8 blocklist, casefolded, loaded once per process."""

    raw = (
        resources.files("ghsci.auth").joinpath("data/common-passwords.txt").read_bytes()
    )
    text = raw.decode("utf-8", errors="replace")
    return frozenset(line.strip().casefold() for line in text.splitlines() if line)


def normalize_password(raw: str) -> str:
    """NFC — NIST SP 800-63B: the same visible password must compare equal
    regardless of how the client composed its code points.

    Half a surrogate pair, which JSON can carry and UTF-8 cannot, becomes
    ``?``: Argon2 would raise on it, a 500 where every other wrong password is
    a 401."""

    return unicodedata.normalize("NFC", raw).encode("utf-8", "replace").decode("utf-8")


def validate_new_password(raw: str) -> str:
    """Apply §4.8 policy; returns the normalized form to hash.

    Raises ``PasswordPolicyError`` with a user-safe reason. No composition
    rules on purpose — length and the blocklist are the controls current
    guidance endorses.
    """

    normalized = normalize_password(raw)
    if len(normalized) < MIN_PASSWORD_CHARS:
        raise PasswordPolicyError(
            f"password must be at least {MIN_PASSWORD_CHARS} characters"
        )
    if len(normalized.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise PasswordPolicyError(
            f"password must be at most {MAX_PASSWORD_BYTES} bytes"
        )
    if normalized.casefold() in _blocklist():
        raise PasswordPolicyError(
            "that password appears in a list of commonly used passwords; choose another"
        )
    return normalized


class PasswordService:
    """Semaphore-bounded Argon2id hashing.

    One instance per process (built by the app factory from
    ``AuthSettings.argon2_max_concurrency``). The dummy hash is minted at
    construction so ``dummy_verify`` performs a bit-for-bit real verify
    against a throwaway credential.
    """

    def __init__(self, *, max_concurrency: int) -> None:
        self._hasher = PasswordHasher(
            memory_cost=_ARGON2_MEMORY_KIB,
            time_cost=_ARGON2_TIME_COST,
            parallelism=_ARGON2_PARALLELISM,
        )
        self._semaphore = threading.BoundedSemaphore(max(1, max_concurrency))
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(24))

    def _acquire(self) -> None:
        if not self._semaphore.acquire(timeout=_ACQUIRE_TIMEOUT_S):
            # The box is saturated with Argon2 work; shed load rather than
            # queue unbounded memory. Deliberately the same error shape as
            # the rate limiter (§4.8).
            raise RateLimitedError(retry_after_s=5)

    def hash(self, password: str) -> str:
        self._acquire()
        try:
            # NFC here as well as in validate_new_password: every hash and
            # verify then compares the same form, whatever the caller passed.
            return self._hasher.hash(normalize_password(password))
        finally:
            self._semaphore.release()

    def verify(self, password_hash: str, password: str) -> bool:
        self._acquire()
        try:
            try:
                return self._hasher.verify(password_hash, normalize_password(password))
            except (VerifyMismatchError, InvalidHashError):
                return False
        finally:
            self._semaphore.release()

    def dummy_verify(self) -> None:
        """Burn one real verify for unknown-email / disabled-account logins
        so their timing matches a wrong password (§4.8)."""

        self._acquire()
        try:
            try:
                self._hasher.verify(self._dummy_hash, "not-the-password")
            except VerifyMismatchError:
                pass
        finally:
            self._semaphore.release()

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)


# --- Token + MAC primitives (stdlib only, §2.7) -----------------------


def new_token() -> str:
    """256-bit URL-safe random value — session ids, invite tokens, recovery
    codes, binding cookies all use this entropy."""

    return secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
    """SHA-256 hex — the at-rest form of every random token. Preimage
    resistance is all that is needed for 256-bit random inputs; Argon2 here
    would be cargo culting."""

    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hmac_value(secret: str, value: str) -> str:
    """HMAC-SHA256 hex under the server secret — for low-entropy inputs
    (IPs, user agents) where a bare hash is a reversible encoding (§4.8),
    and for cookie↔row bindings."""

    return hmac.new(
        secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256
    ).hexdigest()
