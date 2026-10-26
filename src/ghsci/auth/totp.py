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

Binding (plan SEC-8): the user and the key version are the AES-GCM associated
data, so a ciphertext opens only in the row it was sealed for. Without it, one
copied from another user's row, or from an old backup, verified that user's
codes here. Ciphertexts sealed before binding are re-sealed at startup
(:meth:`TotpService.rewrap_unbound`); after that an unbound one is refused.

Recovery codes are 128 random bits, shown in groups of four hex digits. They
are hashed with SHA-256 like every random token (``passwords.hash_token``): at
128 bits no hash speed makes a guess feasible, and a slow hash would only make
each attempt cost the server.
"""

from __future__ import annotations

import base64
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime

import pyotp
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ghsci.auth.passwords import hash_token
from ghsci.storage.ids import AuthUserId, new_row_id
from ghsci.storage.interfaces.identity import IdentityRepository

_TOTP_PERIOD_S = 30
_TOTP_DIGITS = 6
#: ±1 step (§4.9): 30 s of clock skew either way, no more.
_SKEW_STEPS = (0, -1, 1)
_RECOVERY_CODE_COUNT = 10
_RECOVERY_CODE_BYTES = 16  # 128 bits
_NONCE_BYTES = 12
#: The first byte of a ciphertext sealed with associated data. One sealed
#: before binding starts with its random nonce instead, so a blob starting with
#: this byte that does not open bound is tried as an old one (GCM's tag makes
#: the trial safe).
_BOUND = b"\x01"

_log = logging.getLogger("ghsci.auth.totp")


class TotpKeyRingError(ValueError):
    """The configured key ring cannot be parsed or lacks a usable key."""


@dataclass(frozen=True)
class EnrollmentMaterial:
    """Returned exactly once, at enrollment; never stored raw, never logged."""

    provisioning_uri: str
    recovery_codes: list[str]


def _new_recovery_code() -> str:
    digits = secrets.token_hex(_RECOVERY_CODE_BYTES)
    return "-".join(digits[i : i + 4] for i in range(0, len(digits), 4))


def _normalize_recovery_code(raw: str) -> str:
    """As typed, with or without the groups' hyphens, in either case. The
    16-digit codes issued before keep their form, so they still redeem."""
    return "".join(raw.split()).replace("-", "").lower()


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
        # Until rewrap_unbound has re-sealed what was sealed before binding,
        # those ciphertexts still open: closing them first would lock every
        # enrolled administrator out.
        self._unbound_accepted = True

    # --- secret sealing ----------------------------------------------

    @staticmethod
    def _associated_data(user_id: AuthUserId, key_version: str) -> bytes:
        return b"ghsci-totp\x00" + f"{user_id}\x00{key_version}".encode()

    def _seal(self, secret_b32: str, user_id: AuthUserId) -> bytes:
        key = self._ring[self._active_version]
        nonce = secrets.token_bytes(_NONCE_BYTES)
        aad = self._associated_data(user_id, self._active_version)
        return (
            _BOUND + nonce + AESGCM(key).encrypt(nonce, secret_b32.encode("ascii"), aad)
        )

    def _unseal(
        self, ciphertext: bytes, key_version: str, user_id: AuthUserId
    ) -> tuple[str, bool]:
        """(secret, whether it was bound). ``TotpKeyRingError`` for a key the
        ring no longer has; ``InvalidTag`` for a ciphertext that does not open
        in this row, or an unbound one once they are refused."""
        key = self._ring.get(key_version)
        if key is None:
            raise TotpKeyRingError(
                f"TOTP credential sealed under unknown key version {key_version!r};"
                " restore the key to the ring before retiring it"
            )
        if ciphertext[:1] == _BOUND:
            nonce = ciphertext[1 : 1 + _NONCE_BYTES]
            body = ciphertext[1 + _NONCE_BYTES :]
            aad = self._associated_data(user_id, key_version)
            try:
                return AESGCM(key).decrypt(nonce, body, aad).decode("ascii"), True
            except InvalidTag:
                pass  # maybe an unbound one whose nonce starts with the tag byte
        if not self._unbound_accepted:
            raise InvalidTag()
        nonce, body = ciphertext[:_NONCE_BYTES], ciphertext[_NONCE_BYTES:]
        return AESGCM(key).decrypt(nonce, body, None).decode("ascii"), False

    def rewrap_unbound(self, repo: IdentityRepository) -> int:
        """Re-seal, bound, every secret sealed before binding, then refuse
        unbound ones. Run at every start (the API lifespan); the count it
        returns is zero from the second. Confirmation and the replay guard are
        kept. A credential that does not open (a key no longer in the ring) is
        left as it is: it cannot verify either way."""
        resealed = 0
        for credential in repo.list_totp_credentials():
            try:
                secret_b32, bound = self._unseal(
                    credential.secret_ciphertext,
                    credential.key_version,
                    credential.user_id,
                )
            except (TotpKeyRingError, InvalidTag):
                _log.warning(
                    "TOTP credential of user %s does not open; left as it is",
                    credential.user_id,
                )
                continue
            if not bound:
                repo.reseal_totp_credential(
                    credential.user_id,
                    secret_ciphertext=self._seal(secret_b32, credential.user_id),
                    key_version=self._active_version,
                )
                resealed += 1
        self._unbound_accepted = False
        return resealed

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
        raw_codes = [_new_recovery_code() for _ in range(_RECOVERY_CODE_COUNT)]
        with repo.transaction():
            repo.upsert_totp_credential(
                user_id=user_id,
                secret_ciphertext=self._seal(secret_b32, user_id),
                key_version=self._active_version,
                created_at=now,
            )
            repo.replace_recovery_codes(
                user_id,
                [
                    (str(new_row_id()), hash_token(_normalize_recovery_code(code)))
                    for code in raw_codes
                ],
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
        try:
            secret_b32, bound = self._unseal(
                credential.secret_ciphertext, credential.key_version, user_id
            )
        except InvalidTag:
            # Sealed for another user, tampered with, or unbound after the
            # startup re-seal: a refusal, never an error page.
            _log.warning("TOTP credential of user %s does not open", user_id)
            return False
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
            if credential.key_version != self._active_version or not bound:
                # Opportunistic rotation (decrypt-with-old, re-seal-with-new),
                # and binding for one sealed before it.
                repo.reseal_totp_credential(
                    user_id,
                    secret_ciphertext=self._seal(secret_b32, user_id),
                    key_version=self._active_version,
                )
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

        return repo.redeem_recovery_code(
            user_id, hash_token(_normalize_recovery_code(raw_code)), now
        )

    def is_confirmed(self, repo: IdentityRepository, user_id: AuthUserId) -> bool:
        credential = repo.get_totp_credential(user_id)
        return credential is not None and credential.confirmed_at is not None
