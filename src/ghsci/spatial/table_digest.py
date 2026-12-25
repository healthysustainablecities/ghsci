"""Digests of network tables that were defined one row at a time, built a column at a time.

A network's identity hash (``semantic_network_tables_sha256``,
``legacy_network_sha256``) is part of the cache identity of every network and of
every result read from it, so its bytes are fixed: for each row, in order, the
fields a row loop fed ``hashlib`` (``str(id).encode()``, a ``struct.pack`` in
network byte order, a geometry's WKB). SHA-256 gives the same hex for the same
bytes however they are split between updates, so ``update_rows`` builds each
field for a chunk of rows at once (numpy's decimals, one structured array, one
``shapely.to_wkb`` call), joins the chunk's rows and feeds them in one update.
On a London-sized table (1.69M edge rows) the row loop took 26 s.
"""

from __future__ import annotations

import operator
from collections.abc import Callable, Sequence
from itertools import chain, repeat
from typing import Any

import numpy as np
import shapely

#: Rows per ``digest.update``: bounds what a chunk holds (a few MiB of WKB)
#: whatever the table's size.
_CHUNK_ROWS = 65_536

#: A field: each row's bytes, or one ``bytes`` value that every row repeats.
Field = Sequence[bytes] | bytes


def update_rows(
    digest: Any, frame: Any, fields: Callable[[Any], Sequence[Field]]
) -> None:
    """``digest.update`` with each row's ``fields(rows)`` in turn, row after row:
    the bytes a loop over the rows of ``frame`` fed it, one update per chunk.
    ``fields`` is called with each chunk of ``frame``'s rows and returns the
    chunk's fields, at least one of them per row."""
    for start in range(0, len(frame), _CHUNK_ROWS):
        columns = fields(frame.iloc[start : start + _CHUNK_ROWS])
        # Not strict: a constant repeats without end, and the per-row fields
        # all hold one entry per row of the chunk.
        rows = zip(
            *(repeat(f) if isinstance(f, bytes) else f for f in columns), strict=False
        )
        digest.update(b"".join(chain.from_iterable(rows)))


def text_bytes(values: Any) -> list[bytes]:
    """``str(value).encode()`` for each value of a column.

    An integer column is written by numpy, whose decimal is ``str``'s (and has no
    NUL byte for ``tolist`` to strip); any other column is read value by value,
    as iterating its rows reads it."""
    array = np.asarray(values)
    if array.dtype.kind in "iu":
        return array.astype("S").tolist()  # type: ignore[no-any-return]
    return [str(value).encode() for value in values]


def real_numbers(values: Any) -> np.ndarray:
    """``float(value)`` for each value of a column."""
    array = np.asarray(values)
    if array.dtype.kind in "biuf":
        return array.astype(np.float64)
    return np.fromiter((float(v) for v in values), dtype=np.float64, count=len(array))


def whole_numbers(values: Any) -> np.ndarray:
    """Each value of a column as ``struct.pack("q", value)`` takes it: an integer
    that fits 64 bits, never a float, not even a whole one."""
    array = np.asarray(values)
    if array.dtype.kind in "bi" or (
        array.dtype.kind == "u" and not (array > np.iinfo(np.int64).max).any()
    ):
        return array.astype(np.int64)
    return np.fromiter(
        (operator.index(v) for v in values), dtype=np.int64, count=len(array)
    )


def packed_bytes(rows: int, *fields: tuple[str, Any]) -> list[bytes]:
    """``struct.pack`` of ``fields`` for each of ``rows`` rows: one ``(numpy dtype,
    values)`` per field, the dtype big-endian (``">f8"`` for ``"!d"``)."""
    record = np.empty(
        rows, dtype=[(f"f{i}", kind) for i, (kind, _) in enumerate(fields)]
    )
    for i, (_kind, values) in enumerate(fields):
        record[f"f{i}"] = values
    width = record.dtype.itemsize
    return np.frombuffer(record.tobytes(), dtype=f"V{width}").tolist()  # type: ignore[no-any-return]


def wkb_bytes(geometries: Any) -> list[bytes]:
    """``geometry.wkb`` for each geometry (``shapely.to_wkb`` with its defaults)."""
    return shapely.to_wkb(np.asarray(geometries, dtype=object)).tolist()  # type: ignore[no-any-return]


def byte_lengths(blobs: Sequence[bytes]) -> np.ndarray:
    return np.fromiter(map(len, blobs), dtype=np.int64, count=len(blobs))


__all__ = [
    "Field",
    "byte_lengths",
    "packed_bytes",
    "real_numbers",
    "text_bytes",
    "update_rows",
    "whole_numbers",
    "wkb_bytes",
]
