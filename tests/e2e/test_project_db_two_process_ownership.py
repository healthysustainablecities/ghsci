"""Tier 5 — ownership across real processes, including the fd handoff.

Two mechanisms are proved here with actual OS processes rather than doubles,
because both are only correct at the kernel level:

1. an orphaned owner's claim is released by the kernel when it dies, so nothing
   in this codebase has to detect or reap it;
2. the launcher's claim survives being handed to a child by descriptor
   inheritance — and survives the parent closing its own copy, which is the
   difference between ``detach`` and ``release`` and the subtlest thing in the
   whole design.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ghsci.storage.project_lease import (
    ProjectDbBusy,
    ProjectDbHandoff,
    ProjectDbLease,
    handoff_claim_path,
    probe,
)

pytestmark = pytest.mark.e2e


def _spawn_owner(db: Path) -> subprocess.Popen[str]:
    """A separate process that takes the owner lease and holds it."""
    script = textwrap.dedent(f"""
        import time
        from ghsci.storage.project_lease import ProjectDbLease
        lease = ProjectDbLease({str(db)!r}, role="worker")
        lease.acquire()
        print("READY", flush=True)
        time.sleep(60)
    """)
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", script], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout is not None
    assert "READY" in proc.stdout.readline()
    return proc


def test_a_killed_owner_releases_its_claim_with_no_cleanup_code(
    tmp_path: Path,
) -> None:
    """The orphan story, with zero PID probing.

    This is why there is no reaper, no pidfile and no liveness scan: `kill -9`
    the worker and the claim is simply gone. The previous design could not see an
    orphan at all, because ownership lived in one process's memory.
    """
    db = tmp_path / "project.duckdb"
    owner = _spawn_owner(db)
    try:
        holder = probe(db)
        assert holder is not None
        assert holder.pid == owner.pid
        assert holder.alive

        with pytest.raises(ProjectDbBusy):
            ProjectDbLease(db, role="api").acquire()
    finally:
        owner.kill()
        owner.wait(timeout=10)

    assert probe(db) is None
    ProjectDbLease(db, role="api").acquire()


class TestFdHandoff:
    """``detach`` vs ``release`` after the descriptor has been inherited.

    Calling the wrong one silently reopens the exact race the claim exists to
    close — no error, no symptom, just a project two processes both think they
    own. It gets its own real-process test for that reason.
    """

    @staticmethod
    def _child_holding(fd: int, db: Path) -> subprocess.Popen[str]:
        # Mirrors spawn_worker: the child is handed the descriptor via pass_fds
        # and never names it. It exists only to keep the description alive.
        return subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-c",
                'import time; print("UP", flush=True); time.sleep(60)',
            ],
            stdout=subprocess.PIPE,
            text=True,
            pass_fds=(fd,),
        )

    def test_detach_leaves_the_child_holding_it(self, tmp_path: Path) -> None:
        db = tmp_path / "project.duckdb"
        handoff = ProjectDbHandoff(db)
        handoff.acquire()
        assert handoff.fd is not None
        child = self._child_holding(handoff.fd, db)
        assert child.stdout is not None
        assert "UP" in child.stdout.readline()
        try:
            handoff.detach()  # the launcher's success path

            # A third process — any API reader — must still be refused while the
            # worker runs, even though the launcher let go of its descriptor.
            assert _claim_refused_elsewhere(db), (
                "after detach the child must still hold the claim"
            )
        finally:
            child.kill()
            child.wait(timeout=10)

        assert not _claim_refused_elsewhere(db), "the kernel frees it with the child"

    def test_release_would_hand_the_project_away_mid_run(self, tmp_path: Path) -> None:
        """The bug `detach` exists to prevent, demonstrated deliberately.

        ``LOCK_UN`` applies to the shared open file description, so releasing in
        the parent unlocks it for the still-running child too.
        """
        db = tmp_path / "project.duckdb"
        handoff = ProjectDbHandoff(db)
        handoff.acquire()
        assert handoff.fd is not None
        child = self._child_holding(handoff.fd, db)
        assert child.stdout is not None
        assert "UP" in child.stdout.readline()
        try:
            handoff.release()  # WRONG on the success path

            assert not _claim_refused_elsewhere(db), (
                "release drops the claim for the child as well — this is why the "
                "launcher must call detach() after a successful spawn"
            )
        finally:
            child.kill()
            child.wait(timeout=10)


def _claim_refused_elsewhere(db: Path) -> bool:
    """Whether a genuinely separate process is refused the handoff claim."""
    script = textwrap.dedent(f"""
        import sys
        from ghsci.storage.project_lease import ProjectDbBusy, ProjectDbHandoff
        try:
            ProjectDbHandoff({str(db)!r}).acquire()
        except ProjectDbBusy:
            sys.exit(3)
        sys.exit(0)
    """)
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, timeout=30, check=False
    )
    return result.returncode == 3


def test_the_claim_file_is_not_recreated_by_probing(tmp_path: Path) -> None:
    """A probe must not bring into existence the thing it asks about.

    Maintenance tooling probes projects it may be about to delete.
    """
    db = tmp_path / "nested" / "project.duckdb"
    assert probe(db) is None
    assert not handoff_claim_path(db).exists()
    assert not db.parent.exists()


def test_a_lease_survives_the_file_being_looked_at(tmp_path: Path) -> None:
    """Reading holder metadata must not disturb the lock.

    The metadata read is unsynchronised by design — you read it precisely when
    you could not take the lock — so it must never acquire anything itself.
    """
    db = tmp_path / "project.duckdb"
    lease = ProjectDbLease(db, role="api")
    lease.acquire()
    try:
        for _ in range(5):
            assert probe(db) is not None
        assert probe(db).pid == os.getpid()  # type: ignore[union-attr]
    finally:
        lease.release()
