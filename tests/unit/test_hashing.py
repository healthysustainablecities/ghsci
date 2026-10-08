"""Tier 2 — canonical JSON + content hashing (``ghsci._hashing``).

Locks the byte format (sorted keys, ``(",", ":")`` separators, ``default=str``)
so the cache / idempotency / fingerprint keys that depend on it never drift.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

import pytest

from ghsci._hashing import (
    canonical_blob,
    canonical_digest,
    canonical_json,
    sha256_file,
)


@pytest.mark.unit
def test_canonical_json_sorts_keys_and_uses_minimal_separators() -> None:
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    assert canonical_json([1, {"y": 2, "x": 1}]) == '[1,{"x":1,"y":2}]'


@pytest.mark.unit
def test_canonical_json_str_fallback_for_uuid_and_path() -> None:
    u = UUID("00000000-0000-0000-0000-000000000001")
    assert canonical_json({"id": u}) == f'{{"id":"{u}"}}'
    assert canonical_json({"p": Path("/x/y")}) == '{"p":"/x/y"}'


@pytest.mark.unit
def test_canonical_blob_is_utf8_of_json() -> None:
    obj = {"a": "x", "n": 3}
    assert canonical_blob(obj) == canonical_json(obj).encode("utf-8")


@pytest.mark.unit
def test_canonical_digest_is_sha256_of_blob() -> None:
    obj = {"a": 1}
    expected = hashlib.sha256(canonical_blob(obj)).hexdigest()
    assert canonical_digest(obj) == expected
    assert len(canonical_digest(obj)) == 64


@pytest.mark.unit
def test_canonical_is_order_independent_and_idempotent() -> None:
    a = {"x": [1, 2], "y": {"m": 1, "n": 2}}
    b = {"y": {"n": 2, "m": 1}, "x": [1, 2]}
    assert canonical_digest(a) == canonical_digest(b)
    assert canonical_digest(a) == canonical_digest(a)


@pytest.mark.unit
def test_sha256_file_matches_whole_bytes_digest_across_chunks(tmp_path: Path) -> None:
    # Larger than any read buffer the streaming loop uses, and not a multiple
    # of one, so the digest spans several chunks plus a short tail.
    payload = bytes(range(256)) * 12_289
    path = tmp_path / "blob.bin"
    path.write_bytes(payload)
    assert sha256_file(path) == hashlib.sha256(payload).hexdigest()
    assert sha256_file(str(path)) == hashlib.sha256(payload).hexdigest()
