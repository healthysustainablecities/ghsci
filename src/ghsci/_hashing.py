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
from pathlib import Path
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


def tagged_digest(tag: str, *parts: Any) -> str:
    """SHA-256 over a namespacing ``tag`` plus ordered ``parts``, via canonical
    JSON — the single replacement for the ad-hoc
    ``hashlib.sha256("tag|a|b".encode()).hexdigest()`` idiom.

    JSON-encoding the ``(tag, *parts)`` tuple makes the field boundaries
    unambiguous: a part that itself contains the old ``|`` separator can no
    longer collide with a different split of the same concatenation (the latent
    bug in the string-join form, dangerous wherever a part is user/params-derived
    — e.g. a client ``Idempotency-Key`` or a params JSON blob). ``parts`` may be
    any JSON-native or ``str()``-able value (dict, list, UUID, …); dicts get
    sorted keys, so structure — not ordering — determines the digest. ``tag``
    namespaces the result so two callers' keys never collide.
    """
    return canonical_digest((tag, *parts))


def sha256_file(path: str | Path) -> str:
    """SHA-256 hex digest of a file's bytes, streamed — the single helper for
    files (uploads, rasters, PBFs, artifacts) that may not fit in memory."""
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


__all__ = [
    "canonical_blob",
    "canonical_digest",
    "canonical_json",
    "sha256_file",
    "tagged_digest",
]
