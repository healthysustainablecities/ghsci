"""Atomic publication of a built artifact, shared by the materializers.

Both the PMTiles builder and the generation-snapshot builder stage their output
under a temporary name and publish it with a rename, so a reader never observes
a half-written file at the real path — and so a crash leaves a sweepable temp
rather than a plausible-looking artifact.

An artifact a previous generation already built from the same inputs is
published by a hard link instead (``durable_link``): no bytes are written, the
two generations share one file, and deleting either leaves the other's intact.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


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


@contextmanager
def staged_file(destination: Path) -> Iterator[Path]:
    """A hidden path beside ``destination`` to write to, published there at the end. An
    error leaves neither; a writer that died leaves a ``.*.tmp``, which prunes sweep."""
    staged = destination.with_name(f".{uuid4().hex}-{destination.name}.tmp")
    try:
        yield staged
        durable_replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)


def durable_link(source: Path, destination: Path) -> None:
    """Publish ``source``'s file at ``destination`` as a hard link, atomically.

    Staged under a hidden name ending in the destination's own name, so the
    builders' temp sweeps match it, then renamed over the destination. Raises
    ``OSError`` where the two paths cannot share a file (another filesystem);
    the caller then builds instead."""
    staged = destination.with_name(f".{uuid4().hex}-{destination.name}")
    os.link(source, staged)
    try:
        durable_replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)


def published_elsewhere(directory: Path, name: str) -> Path | None:
    """``name`` as another generation (a sibling of ``directory``) published it,
    or ``None``. Only for a name that is the digest of its inputs, so the same
    name anywhere is the same bytes."""
    for sibling in directory.parent.glob(f"*/{name}"):
        if sibling.parent != directory and sibling.is_file():
            return sibling
    return None


__all__ = ["durable_link", "durable_replace", "published_elsewhere", "staged_file"]
