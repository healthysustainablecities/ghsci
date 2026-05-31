"""Shared content-fingerprint helpers for loaders that read external files.

Loaders that read bytes off disk must implement ``source_fingerprint`` so the
runner can extend the ingestion idempotency key with content identity — without
it, a re-apply after the source bytes change at the same path could reuse a
stale ``succeeded`` ingestion_run and silently rewrite canonical rows under the
prior run's lineage (see ``loaders/runner.py`` contract).

Every such loader streams SHA-256 over the file bytes with the same guard +
loop. This module is the single home for that logic so it is not copied per
loader. Two entry points:

- ``stream_file_into`` — the core chunked-read loop, for loaders that keep
  bespoke validation/error messages (e.g. ``RasterGridLoader``'s "multi-tile"
  rejection) and only need to share the streaming.
- ``sha256_files`` — full validate-then-hash over one or more paths, for
  loaders with no bespoke message requirements (Region / Poi / OpenSpace).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

# 64 KiB read buffer. The buffer size only affects I/O batching, not the
# resulting digest, so loaders that previously used a different chunk size
# produce identical fingerprints after moving onto this helper.
_CHUNK_SIZE = 65536


def stream_file_into(digest: hashlib._Hash, path: str | Path) -> None:
    """Stream ``path``'s bytes into ``digest`` in chunks.

    The caller owns existence / symlink / is-file validation and any
    loader-specific error messages; this function only does the read loop so
    that part is not duplicated across loaders.
    """
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK_SIZE), b""):
            digest.update(chunk)


def sha256_files(
    paths: Sequence[str | Path],
    *,
    reject_symlinks: bool = True,
    error_prefix: str = "source_fingerprint",
    separator: bytes = b"|",
) -> str:
    """SHA-256 over the bytes of every path in ``paths``, in order.

    ``separator`` is written after each file so ordering is unambiguous and a
    single-file fingerprint can never collide with a multi-file one. Order
    matters: reordering ``paths`` changes the digest (which is correct when the
    order carries meaning, e.g. per-feed namespacing).

    Raises ``FileNotFoundError`` for a missing path, ``ValueError`` for a
    symlink (when ``reject_symlinks``) or a non-file path — never returns a
    "missing content" sentinel, so the apply fails loud rather than reusing a
    stale ingestion_run under the wrong lineage.
    """
    digest = hashlib.sha256()
    for path in paths:
        p = Path(path)
        if reject_symlinks and p.is_symlink():
            raise ValueError(
                f"{error_prefix}: {p!s} is a symlink; pass the regular-file "
                "target directly so the idempotency key tracks the bytes the "
                "operator intended."
            )
        if not p.exists():
            raise FileNotFoundError(f"{error_prefix}: {p!s} not found")
        if not p.is_file():
            raise ValueError(f"{error_prefix}: {p!s} is not a file")
        stream_file_into(digest, p)
        digest.update(separator)
    return digest.hexdigest()
