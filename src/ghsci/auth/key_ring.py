"""A versioned AES-256-GCM key ring for secrets that must be read back.

The format and the rotation story are the TOTP ring's (``auth/totp.py``,
21_MULTI_USER.md §4.9): ``version:urlsafe-b64,...``, 32-byte keys, the FIRST
entry seals and every entry opens, so rotating is "put a new key first, keep the
old one until nothing is sealed under it". Each ring is its own setting: a
ring protects one kind of secret, and rotating it must not touch another's.

The associated data is the caller's ``context`` (whose secret, for what) and the
key version, so a ciphertext opens only where it was sealed for: one copied to
another row, another project or another version does not.
"""

from __future__ import annotations

import base64
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12


class KeyRingError(ValueError):
    """The ring cannot be read, or a ciphertext does not open with it."""


class KeyRing:
    """Seal with the active key, open with any key of the ring."""

    def __init__(self, configured: str, *, name: str) -> None:
        """``name`` is the setting the ring comes from, for the errors."""
        self._name = name
        self._ring: dict[str, bytes] = {}
        for entry in configured.split(","):
            version, _, encoded = entry.strip().partition(":")
            if not version and not encoded:
                continue
            if not version or not encoded:
                raise KeyRingError(f"{name}: entries are 'version:urlsafe-b64'")
            try:
                key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            except ValueError as exc:
                raise KeyRingError(
                    f"{name}: key {version!r} is not valid base64"
                ) from exc
            if len(key) != 32:
                raise KeyRingError(
                    f"{name}: key {version!r} must decode to 32 bytes (AES-256), "
                    f"got {len(key)}"
                )
            self._ring.setdefault(version, key)
        if not self._ring:
            raise KeyRingError(f"{name} is empty")
        self.active_version = next(iter(self._ring))

    def seal(self, plaintext: bytes, *, context: bytes) -> tuple[str, bytes]:
        """``(key version, nonce + ciphertext)``, sealed with the active key."""
        version = self.active_version
        nonce = secrets.token_bytes(_NONCE_BYTES)
        sealed = AESGCM(self._ring[version]).encrypt(
            nonce, plaintext, _associated_data(context, version)
        )
        return version, nonce + sealed

    def open(self, ciphertext: bytes, *, key_version: str, context: bytes) -> bytes:
        key = self._ring.get(key_version)
        if key is None:
            raise KeyRingError(
                f"sealed under key {key_version!r}, which {self._name} no longer "
                "has: put it back in the ring until nothing is sealed under it"
            )
        nonce, body = ciphertext[:_NONCE_BYTES], ciphertext[_NONCE_BYTES:]
        try:
            return AESGCM(key).decrypt(
                nonce, body, _associated_data(context, key_version)
            )
        except InvalidTag as exc:
            raise KeyRingError("the secret does not open here") from exc


def _associated_data(context: bytes, key_version: str) -> bytes:
    return context + b"\x00" + key_version.encode()


__all__ = ["KeyRing", "KeyRingError"]
