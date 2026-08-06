"""Tier 5 — the DuckDB facts the ownership design is built on.

Every one of these was verified by hand against the pinned DuckDB before the
lease was designed, and each one, if it changed, would silently break something
that currently works. That is precisely the kind of assumption that should be a
test rather than a memory of a docs page — the behaviour is version-dependent,
the official documentation does not state all of it, and a stale belief here is
how you end up with two processes writing one file.

Read this file as the specification the rest of the ownership code assumes.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import duckdb
import pytest

pytestmark = pytest.mark.e2e


def _holder_script(db: Path, *, read_only: bool) -> str:
    return textwrap.dedent(f"""
        import duckdb, sys, time
        con = duckdb.connect({str(db)!r}, read_only={read_only!r})
        print("READY", flush=True)
        time.sleep(30)
    """)


class _Holder:
    """A real second process holding ``db`` open until told to stop."""

    def __init__(self, db: Path, *, read_only: bool = False) -> None:
        self._proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _holder_script(db, read_only=read_only)],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self._proc.stdout is not None
        line = self._proc.stdout.readline()
        assert "READY" in line, f"holder failed to start: {line!r}"

    def stop(self) -> None:
        self._proc.kill()
        self._proc.wait(timeout=10)


def _refused(db: Path, **connect_kwargs: object) -> bool:
    try:
        duckdb.connect(str(db), **connect_kwargs).close()  # type: ignore[arg-type]
    except duckdb.IOException:
        return True
    return False


def _refused_elsewhere(db: Path) -> bool:
    """Whether a genuinely separate process is refused.

    Needed wherever THIS process is the holder: an in-process ``connect`` shares
    the instance and always succeeds (see
    :meth:`TestWithinOneProcess.test_a_second_connect_in_one_process_succeeds`),
    so asking in-process would answer a different question.
    """
    probe = "import duckdb,sys\nduckdb.connect(sys.argv[1]).close()"
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe, str(db)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result.returncode != 0


@pytest.fixture
def seeded_db(tmp_path: Path) -> Path:
    db = tmp_path / "project.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE t(x INT); INSERT INTO t VALUES (1)")
    con.close()
    return db


class TestAcrossProcesses:
    """One owner at a time — in both directions."""

    def test_a_read_write_holder_refuses_everyone(self, seeded_db: Path) -> None:
        # Including read-only openers. This is the fact that kills the otherwise
        # obvious design ("let the API keep serving reads read-only during an
        # ingest"): DuckDB will not have it, so the API must be refused at the
        # gate instead, with a typed 409 the UI understands.
        holder = _Holder(seeded_db)
        try:
            assert _refused(seeded_db)
            assert _refused(seeded_db, read_only=True)
            assert _refused(seeded_db, config={"access_mode": "READ_ONLY"})
        finally:
            holder.stop()

    def test_a_read_only_holder_still_refuses_a_writer(self, seeded_db: Path) -> None:
        # The other direction, and the reason the lease is exclusive-only: if the
        # API held read-only handles it would lock the apply worker OUT, turning a
        # read optimisation into a total ingest failure.
        holder = _Holder(seeded_db, read_only=True)
        try:
            assert _refused(seeded_db)
            assert not _refused(seeded_db, read_only=True), "readers may share"
        finally:
            holder.stop()

    def test_the_lock_dies_with_the_holding_process(self, seeded_db: Path) -> None:
        # The property the whole orphan story rests on: no reaper, no pidfile, no
        # liveness probe — the kernel cleans up after a SIGKILLed worker.
        holder = _Holder(seeded_db)
        assert _refused(seeded_db)
        holder.stop()
        assert not _refused(seeded_db)


class TestWithinOneProcess:
    """What DuckDB does NOT protect, and what a handover relies on."""

    def test_a_second_connect_in_one_process_succeeds(self, seeded_db: Path) -> None:
        # DuckDB shares the instance rather than refusing, so its own lock cannot
        # catch a second DuckdbBackend opening the same project. The flock lease
        # can and does — see tests/unit/storage/test_project_lease.py.
        first = duckdb.connect(str(seeded_db))
        try:
            second = duckdb.connect(str(seeded_db))
            assert second.execute("SELECT count(*) FROM t").fetchone() == (1,)
            second.close()
        finally:
            first.close()

    def test_closing_the_root_frees_the_file_despite_a_live_cursor(
        self, seeded_db: Path
    ) -> None:
        # THE assumption behind close_project_backend. Every API read runs on a
        # per-thread `root.cursor()`, documented as "an independent connection to
        # the same database" — and DuckDB's file lock belongs to the instance, not
        # the connection. If closing the root ever stopped releasing the file
        # while a cursor was outstanding, the handover to the apply worker would
        # deadlock every time a request happened to be in flight.
        root = duckdb.connect(str(seeded_db))
        cursor = root.cursor()
        cursor.execute("SELECT * FROM t").fetchall()
        assert _refused_elsewhere(seeded_db), "held while open"

        root.close()

        assert not _refused_elsewhere(seeded_db), (
            "root.close() must release the file even with a live cursor; "
            "if this fails, close_project_backend can no longer hand over"
        )
        cursor.close()

    def test_a_cursor_used_after_that_close_is_not_a_fatal(
        self, seeded_db: Path
    ) -> None:
        # The other half: an in-flight read at handover time raises
        # ConnectionException, NOT a FatalException. That distinction is what lets
        # the threadsafe guard answer 409 instead of poisoning the instance and
        # returning 500 — see classify_duckdb_error's "closed" verdict.
        root = duckdb.connect(str(seeded_db))
        cursor = root.cursor()
        root.close()

        with pytest.raises(duckdb.ConnectionException):
            cursor.execute("SELECT * FROM t").fetchall()
