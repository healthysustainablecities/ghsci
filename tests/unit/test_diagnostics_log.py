"""Tier 2 — diagnostic logs are HARD bounded and byte-faithful.

The bound has to hold for arbitrary input, not just well-behaved input. A stock
``RotatingFileHandler`` rotates *after* writing, so one record larger than
``maxBytes`` lands whole and the file exceeds the limit — and on this deployment
the same disk holds every project database, so "usually bounded" is not a bound.

Byte fidelity matters for the same reason the log exists: the worker's stream
carries native GDAL/GEOS output and ``PYTHONFAULTHANDLER`` stack dumps, which
are not text records and may not be valid UTF-8. Decoding or reformatting them
would destroy the crash evidence.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ghsci.diagnostics_log import BoundedRotatingHandler, BoundedRotatingWriter


def _total_bytes(directory: Path) -> int:
    return sum(f.stat().st_size for f in directory.iterdir() if f.is_file())


@pytest.mark.unit
def test_single_write_far_larger_than_the_cap_still_respects_it(
    tmp_path: Path,
) -> None:
    """THE case a stock rotating handler fails.

    Without capacity-based splitting this test passes only by accident — the
    overshoot is exactly however much the caller happened to pass in one go.
    """
    writer = BoundedRotatingWriter(tmp_path / "worker.log", max_bytes=1000, backups=2)
    writer.write(b"X" * 10_000)
    writer.close()

    assert _total_bytes(tmp_path) <= 1000 * 3


@pytest.mark.unit
def test_chunk_larger_than_max_bytes_respects_the_cap(tmp_path: Path) -> None:
    """The writer must not assume the caller's chunk fits in one file.

    The worker pump reads fixed 64 KiB chunks; if ``max_bytes`` were ever tuned
    below that, an assumption-based implementation would silently overshoot on
    every single write.
    """
    writer = BoundedRotatingWriter(tmp_path / "worker.log", max_bytes=100, backups=1)
    for _ in range(20):
        writer.write(b"Y" * 500)
    writer.close()

    assert _total_bytes(tmp_path) <= 100 * 2


@pytest.mark.unit
def test_newest_content_survives_rotation(tmp_path: Path) -> None:
    """Dropping the OLDEST slice is what makes the cap useful: a crash tail is
    the part worth keeping."""
    path = tmp_path / "worker.log"
    writer = BoundedRotatingWriter(path, max_bytes=100, backups=1)
    writer.write(b"A" * 100)
    writer.write(b"B" * 100)
    writer.write(b"NEWEST")
    writer.close()

    assert b"NEWEST" in path.read_bytes()


@pytest.mark.unit
def test_bytes_pass_through_unchanged(tmp_path: Path) -> None:
    """Invalid UTF-8 must survive verbatim — a faulthandler dump is not text."""
    path = tmp_path / "worker.log"
    raw = b"\xff\xfe native \x00 stack \x80\x81 dump\n"
    writer = BoundedRotatingWriter(path, max_bytes=10_000, backups=1)
    writer.write(raw)
    writer.close()

    assert path.read_bytes() == raw


@pytest.mark.unit
def test_handler_truncates_an_oversized_record_before_emitting(
    tmp_path: Path,
) -> None:
    """Truncating BEFORE emit is what makes the handler's bound hard; a stock
    handler writes the record whole and only then notices it should rotate."""
    path = tmp_path / "worker.log"
    handler = BoundedRotatingHandler(
        path, max_bytes=1_000_000, backups=1, max_record_bytes=500
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    record = logging.LogRecord("t", logging.INFO, "p", 1, "Z" * 50_000, None, None)

    handler.emit(record)
    handler.close()

    written = path.read_bytes()
    assert len(written) <= 500
    assert b"truncated" in written


@pytest.mark.unit
def test_handler_never_raises_into_application_code(tmp_path: Path) -> None:
    """This handler is most active while something else is already going wrong,
    so it must not add a second failure to the first."""

    class _Exploding(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            raise RuntimeError("formatter exploded")

    handler = BoundedRotatingHandler(tmp_path / "worker.log")
    handler.setFormatter(_Exploding())
    handler.handleError = lambda record: None  # type: ignore[method-assign]

    handler.emit(logging.LogRecord("t", logging.INFO, "p", 1, "x", None, None))
    handler.close()
