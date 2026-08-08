"""Administrator TOTP (21_MULTI_USER.md §4.9).

The secret is the one credential that must be *recoverable* for
verification, so it is the one that is encrypted rather than hashed:
AES-256-GCM under a **versioned key ring** (``GHSCI_AUTH__TOTP_ENCRYPTION_KEYS``
— ``version:urlsafe-b64,...``, first entry active). Decrypting with a
historical key transparently re-encrypts with the active one, so key
rotation is a config change plus normal use, and retirement is "no
credential names it any more".

Replay: the accepted time step is claimed **transactionally** in the
repository (a conditional write), so the same code can never verify twice —
including across the ±1-step skew window, because a claim at step N also
blocks N-1.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime

import pyotp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ghsci.auth.passwords import hash_token
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import IdentityRepository

_TOTP_PERIOD_S = 30
_TOTP_DIGITS = 6
#: ±1 step (§4.9): 30 s of clock skew either way, no more.
_SKEW_STEPS = (0, -1, 1)
_RECOVERY_CODE_COUNT = 10
_NONCE_BYTES = 12


class TotpKeyRingError(ValueError):
    """The configured key ring cannot be parsed or lacks a usable key."""


@dataclass(frozen=True)
class EnrollmentMaterial:
    """Returned exactly once, at enrollment; never stored raw, never logged."""

    provisioning_uri: str
    recovery_codes: list[str]


def _parse_key_ring(configured: str) -> tuple[str, dict[str, bytes]]:
    """``version:urlsafe-b64,...`` → (active_version, {version: key})."""

    ring: dict[str, bytes] = {}
    active: str | None = None
    for entry in configured.split(","):
        entry = entry.strip()
        if not entry:
            continue
        version, _, encoded = entry.partition(":")
        if not version or not encoded:
            raise TotpKeyRingError(
                "totp_encryption_keys entries must be 'version:urlsafe-b64'"
            )
        try:
            key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        except ValueError as exc:
            raise TotpKeyRingError(f"key {version!r} is not valid base64") from exc
        if len(key) != 32:
            raise TotpKeyRingError(
                f"key {version!r} must decode to 32 bytes (AES-256), got {len(key)}"
            )
        ring[version] = key
        if active is None:
            active = version
    if active is None:
        raise TotpKeyRingError("totp_encryption_keys is empty")
    return active, ring


class TotpService:
    """Enroll / confirm / verify / recover, over the repository."""

    def __init__(self, configured_keys: str, *, issuer: str = "GHSCI") -> None:
        self._active_version, self._ring = _parse_key_ring(configured_keys)
        self._issuer = issuer

    # --- secret sealing ----------------------------------------------

    def _seal(self, secret_b32: str) -> bytes:
        key = self._ring[self._active_version]
        nonce = secrets.token_bytes(_NONCE_BYTES)
        return nonce + AESGCM(key).encrypt(nonce, secret_b32.encode("ascii"), None)

    def _unseal(self, ciphertext: bytes, key_version: str) -> str:
        key = self._ring.get(key_version)
        if key is None:
            raise TotpKeyRingError(
                f"TOTP credential sealed under unknown key version {key_version!r};"
                " restore the key to the ring before retiring it"
            )
        nonce, body = ciphertext[:_NONCE_BYTES], ciphertext[_NONCE_BYTES:]
        return AESGCM(key).decrypt(nonce, body, None).decode("ascii")

    # --- lifecycle ----------------------------------------------------

    def enroll(
        self,
        repo: IdentityRepository,
        user_id: AuthUserId,
        account_label: str,
        *,
        now: datetime,
    ) -> EnrollmentMaterial:
        """Mint a secret + recovery codes; credential stays unconfirmed until
        one valid code arrives. Re-enrolling before confirmation replaces the
        secret — a fresh QR, not an error."""

        secret_b32 = pyotp.random_base32()
        raw_codes = [secrets.token_hex(8) for _ in range(_RECOVERY_CODE_COUNT)]
        with repo.transaction():
            repo.upsert_totp_credential(
                user_id=user_id,
                secret_ciphertext=self._seal(secret_b32),
                key_version=self._active_version,
                created_at=now,
            )
            repo.replace_recovery_codes(
                user_id,
                [(str(uuid.uuid4()), hash_token(code)) for code in raw_codes],
                created_at=now,
            )
        uri = pyotp.TOTP(
            secret_b32, digits=_TOTP_DIGITS, interval=_TOTP_PERIOD_S
        ).provisioning_uri(name=account_label, issuer_name=self._issuer)
        return EnrollmentMaterial(provisioning_uri=uri, recovery_codes=raw_codes)

    def verify_code(
        self,
        repo: IdentityRepository,
        user_id: AuthUserId,
        code: str,
        *,
        now: datetime,
        confirm: bool = False,
    ) -> bool:
        """Constant-shape verification with transactional replay protection.

        Finds which skew step (if any) produced ``code``, then **claims** that
        step — the conditional write is what makes replay impossible, not the
        comparison. ``confirm=True`` additionally marks the credential
        confirmed (first successful code at enrollment)."""

        credential = repo.get_totp_credential(user_id)
        if credential is None:
            return False
        secret_b32 = self._unseal(credential.secret_ciphertext, credential.key_version)
        totp = pyotp.TOTP(secret_b32, digits=_TOTP_DIGITS, interval=_TOTP_PERIOD_S)
        current_step = int(now.timestamp()) // _TOTP_PERIOD_S
        matched_step: int | None = None
        for offset in _SKEW_STEPS:
            step = current_step + offset
            candidate = totp.at(step * _TOTP_PERIOD_S)
            if secrets.compare_digest(candidate, code):
                matched_step = step
                break
        if matched_step is None:
            return False
        with repo.transaction():
            if not repo.claim_totp_time_step(user_id, matched_step):
                return False
            if confirm and credential.confirmed_at is None:
                repo.confirm_totp(user_id, now)
            if credential.key_version != self._active_version:
                # Opportunistic rotation: decrypt-with-old, re-seal-with-new.
                repo.upsert_totp_credential(
                    user_id=user_id,
                    secret_ciphertext=self._seal(secret_b32),
                    key_version=self._active_version,
                    created_at=credential.created_at,
                )
                repo.confirm_totp(user_id, credential.confirmed_at or now)
                repo.claim_totp_time_step(user_id, matched_step)
        return True

    def redeem_recovery_code(
        self,
        repo: IdentityRepository,
        user_id: AuthUserId,
        raw_code: str,
        *,
        now: datetime,
    ) -> bool:
        """Single-use, hashed at rest, one winner under concurrency."""

        return repo.redeem_recovery_code(user_id, hash_token(raw_code), now)

    def is_confirmed(self, repo: IdentityRepository, user_id: AuthUserId) -> bool:
        credential = repo.get_totp_credential(user_id)
        return credential is not None and credential.confirmed_at is not None
