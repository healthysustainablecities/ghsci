"""Canonical JSON serialization + content hashing — single source of truth.

Cache keys, idempotency keys, fingerprints, etags, and cursor tokens across the
codebase all need a *stable* JSON encoding (sorted keys, minimal separators,
``str()`` fallback for UUID / Path / datetime, …). Centralizing it here removes
the scattered ``json.dumps(..., sort_keys=True)`` callsites that did NOT all
agree on ``separators`` / ``default`` — two "canonical" encodings of the same
object could otherwise hash differently and silently break a cache or
idempotency key.

These are internal content hashes, never an interop wire format, so stdlib
``json`` + ``hashlib`` is the right altitude — no canonicalization library
(RFC 8785 / orjson) dependency is warranted.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    """Deterministic JSON string: keys sorted, minimal separators, ``str()``
    fallback for non-JSON-native values (UUID, Path, datetime, …)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def canonical_blob(obj: Any) -> bytes:
    """:func:`canonical_json` UTF-8 encoded — the bytes to hash / base64 / store."""
    return canonical_json(obj).encode("utf-8")


def canonical_digest(obj: Any) -> str:
    """SHA-256 hex digest of :func:`canonical_blob`."""
    return hashlib.sha256(canonical_blob(obj)).hexdigest()


__all__ = ["canonical_blob", "canonical_digest", "canonical_json"]
