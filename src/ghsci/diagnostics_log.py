"""Bounded, rotating diagnostic logs for apply runs.

Two writers, because the two sources have genuinely different shapes:

* The apply **worker** is a subprocess whose stdout/stderr carries raw **bytes** —
  native GDAL/GEOS chatter and ``PYTHONFAULTHANDLER`` stack dumps, which are not
  logging records and may not even be valid UTF-8. Decoding or reformatting that
  would destroy the crash evidence it exists to preserve.
* **In-process** runs (``indicator_computation``, ``report_generation``, dev applies) produce
  ordinary ``LogRecord``s.

Why not ``logging.handlers.RotatingFileHandler`` for either: it rotates *after*
writing, so a single record larger than ``maxBytes`` lands whole and the file
exceeds the limit. On a single-host deployment where the same disk holds every
project database, "usually bounded" is not a bound — a runaway worker can fill
the disk before it exits, taking down the databases this whole subsystem exists
to protect.

So the bound here is enforced by splitting on **remaining capacity**: no single
write can exceed what is left in the current file, whatever the caller passes.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

__all__ = ["BoundedRotatingHandler", "BoundedRotatingWriter"]

_ELISION = b"\n[... truncated: record exceeded the per-record limit ...]\n"


class BoundedRotatingWriter:
    """Append-only byte writer with a hard retention ceiling.

    Retains at most ``max_bytes * (backups + 1)``, and — unlike a stock rotating
    handler — that holds for ANY input size, because writes are split to the
    space remaining in the current file rather than appended whole and checked
    afterwards.

    Bytes pass through unchanged: no decode, no reformat, so a faulthandler dump
    survives verbatim.
    """

    def __init__(self, path: Path, *, max_bytes: int, backups: int) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self._path = Path(path)
        self._max_bytes = max_bytes
        self._backups = max(0, backups)
        self._lock = threading.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self._path.open("ab")
        self._size = self._path.stat().st_size

    def write(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            view = memoryview(data)
            while view:
                room = self._max_bytes - self._size
                if room <= 0:
                    self._rotate()
                    room = self._max_bytes
                # THE bound. Splitting on remaining capacity is what makes the
                # ceiling hold for an oversized single write; appending the
                # whole chunk and rotating afterwards would overshoot by
                # however much the caller happened to pass.
                take = min(len(view), room)
                self._fh.write(view[:take])
                self._size += take
                view = view[take:]
            self._fh.flush()

    def _rotate(self) -> None:
        self._fh.close()
        # Oldest first, so each rename lands on a free name.
        for index in range(self._backups, 0, -1):
            source = (
                self._path
                if index == 1
                else self._path.with_suffix(f".log.{index - 1}")
            )
            target = self._path.with_suffix(f".log.{index}")
            if source.exists():
                if index == self._backups and target.exists():
                    target.unlink()
                source.replace(target)
        if self._backups == 0 and self._path.exists():
            self._path.unlink()
        self._fh = self._path.open("ab")
        self._size = 0

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()


class BoundedRotatingHandler(logging.Handler):
    """``logging.Handler`` over :class:`BoundedRotatingWriter`.

    Oversized records are truncated **before** emit, with an explicit marker.
    Truncating first is what makes the bound hard — a stock handler writes the
    record whole and only then notices it should have rotated.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = 10 * 1024 * 1024,
        backups: int = 4,
        max_record_bytes: int = 1024 * 1024,
    ) -> None:
        super().__init__()
        self._writer = BoundedRotatingWriter(path, max_bytes=max_bytes, backups=backups)
        self._max_record_bytes = max_record_bytes

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = (self.format(record) + "\n").encode("utf-8", errors="replace")
            if len(payload) > self._max_record_bytes:
                keep = max(0, self._max_record_bytes - len(_ELISION))
                payload = payload[:keep] + _ELISION
            self._writer.write(payload)
        except Exception:  # noqa: BLE001
            # A logging handler must never raise into application code — least
            # of all this one, which is most active while something else is
            # already going wrong.
            self.handleError(record)

    def close(self) -> None:
        try:
            self._writer.close()
        finally:
            super().close()
