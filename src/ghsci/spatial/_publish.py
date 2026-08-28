"""Atomic publication of a built artifact, shared by the materializers.

Both the PMTiles builder and the generation-snapshot builder stage their output
under a temporary name and publish it with a rename, so a reader never observes
a half-written file at the real path — and so a crash leaves a sweepable temp
rather than a plausible-looking artifact.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def sha256_of(path: Path) -> str:
    """Streaming digest — artifacts are far too large to read whole."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def durable_replace(source: Path, destination: Path) -> None:
    """Fsync the file, atomically publish it, then fsync its directory.

    The directory fsync is the part that is easy to omit and expensive to
    debug: without it the rename can still be lost on power failure, leaving
    the artifact absent while everything that recorded it insists it exists.
    """
    with source.open("rb") as stream:
        os.fsync(stream.fileno())
    os.replace(source, destination)
    directory_fd = os.open(destination.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


__all__ = ["durable_replace", "sha256_of"]
