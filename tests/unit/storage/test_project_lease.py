"""The per-project ownership claims, and the ``flock`` facts they rest on.

Several of these look like they are testing the operating system rather than our
code, and that is deliberate: the design is only correct because ``flock`` binds
to the *open file description* rather than the process. If that ever stopped
being true — a platform change, a container filesystem, a well-meaning refactor
onto ``fcntl`` record locks — the lease would silently stop excluding anything.
These tests are where that gets caught.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ghsci.storage.project_lease import (
    LeaseHolder,
    ProjectDbBusy,
    ProjectDbHandoff,
    ProjectDbLease,
    handoff_claim_path,
    is_lease_sidecar,
    owner_lease_path,
    probe,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path: Path) -> Path:
    """A project DB path. The file need not exist — the lease guards the *name*."""
    return tmp_path / "project.duckdb"


def test_lock_paths_append_rather_than_replace_the_suffix(db: Path) -> None:
    # Replacing `.duckdb` would collide for two databases in one directory, and
    # would also hide which file a stray lock belongs to.
    assert owner_lease_path(db).name == "project.duckdb.ghsci-owner.lock"
    assert handoff_claim_path(db).name == "project.duckdb.ghsci-handoff.lock"
    assert is_lease_sidecar(owner_lease_path(db))
    assert is_lease_sidecar(handoff_claim_path(db))
    assert not is_lease_sidecar(db)


# The single fact the whole gate depends on. `flock` is per open file
# description, so a second lease conflicts even inside ONE process — which is
# what catches a second DuckdbBackend, something DuckDB's own lock does not do
# (it happily allows two connects in one process).
def test_a_second_lease_conflicts_even_in_the_same_process(db: Path) -> None:
    first = ProjectDbLease(db, role="api")
    first.acquire()
    try:
        with pytest.raises(ProjectDbBusy) as caught:
            ProjectDbLease(db, role="worker").acquire()
        assert caught.value.holder is not None
        assert caught.value.holder.pid == os.getpid()
        assert caught.value.holder.role == "api"
        assert caught.value.holder.alive
    finally:
        first.release()

    # Released means genuinely available, not merely un-flagged.
    second = ProjectDbLease(db, role="worker")
    second.acquire()
    second.release()


def test_owner_and_handoff_are_independent_claims(db: Path) -> None:
    # The launcher holds the handoff while the API still owns the file; they must
    # not exclude each other or the handover could never start.
    owner = ProjectDbLease(db, role="api")
    handoff = ProjectDbHandoff(db)
    owner.acquire()
    handoff.acquire()
    try:
        assert owner.fd is not None
        assert handoff.fd is not None
    finally:
        handoff.release()
        owner.release()


def test_release_is_idempotent_and_never_raises(db: Path) -> None:
    lease = ProjectDbLease(db, role="api")
    lease.release()  # never acquired
    lease.acquire()
    lease.release()
    lease.release()  # already released


def test_context_manager_releases_on_the_way_out(db: Path) -> None:
    with ProjectDbLease(db, role="api"):
        assert probe(db) is not None
    assert probe(db) is None


class TestDetachVersusRelease:
    """The asymmetry the fd handoff depends on, and the reason it has its own test.

    ``detach`` closes our descriptor and leaves the lock held by whoever else
    shares the description; ``release`` unlocks it for everyone. Getting these two
    the wrong way round on the spawn path reopens the exact race the claim exists
    to close, and does so invisibly.
    """

    def test_detach_leaves_the_claim_held(self, db: Path) -> None:
        handoff = ProjectDbHandoff(db)
        handoff.acquire()
        # Stand in for the spawned child: a dup shares the open file description
        # exactly as an inherited fd does.
        inherited = os.dup(handoff.fd or -1)
        try:
            handoff.detach()
            with pytest.raises(ProjectDbBusy):
                ProjectDbHandoff(db).acquire()
        finally:
            os.close(inherited)

        # Once the "child" is gone the kernel drops it — no cleanup code ran.
        ProjectDbHandoff(db).acquire()

    def test_release_drops_the_claim_for_the_child_too(self, db: Path) -> None:
        handoff = ProjectDbHandoff(db)
        handoff.acquire()
        inherited = os.dup(handoff.fd or -1)
        try:
            handoff.release()
            # This is the bug `detach` exists to prevent: the child still holds a
            # descriptor, yet the claim is gone and anyone may take the database.
            taken = ProjectDbHandoff(db)
            taken.acquire()
            taken.release()
        finally:
            os.close(inherited)


class TestProbe:
    def test_reports_free_absent_and_held(self, db: Path) -> None:
        assert probe(db) is None  # nothing has ever been taken

        lease = ProjectDbLease(db, role="worker")
        lease.acquire()
        try:
            holder = probe(db)
            assert holder is not None
            assert holder.pid == os.getpid()
            assert holder.role == "worker"
        finally:
            lease.release()

        assert probe(db) is None

    def test_sees_a_project_that_is_only_mid_launch(self, db: Path) -> None:
        # No owner yet — but emphatically not free. Reporting free here is how a
        # reader steals the file from a worker milliseconds before it opens.
        handoff = ProjectDbHandoff(db)
        handoff.acquire()
        try:
            assert probe(db) is not None
        finally:
            handoff.release()

    def test_creates_nothing(self, db: Path, tmp_path: Path) -> None:
        # A probe that creates its own lock file would make "is anyone there?"
        # leave evidence, and a probe run by maintenance tooling must not write
        # into a directory it may be about to delete.
        nested = tmp_path / "not-yet" / "project.duckdb"
        assert probe(nested) is None
        assert not nested.parent.exists()
        assert list(tmp_path.iterdir()) == []

    def test_survives_a_garbage_metadata_line(self, db: Path) -> None:
        lease = ProjectDbLease(db, role="api")
        lease.acquire()
        try:
            # Unsynchronised reads can observe a torn write; a holder we cannot
            # describe must still be reported as a holder.
            owner_lease_path(db).write_text("{not json at all", encoding="utf-8")
            holder = probe(db)
            assert holder is not None
            assert holder.pid is None
        finally:
            lease.release()


def test_holder_describe_degrades_without_a_pid() -> None:
    assert LeaseHolder().describe() == "held by another process"
    described = LeaseHolder(pid=4711, role="worker", alive=False).describe()
    assert "4711" in described
    assert "no longer running" in described


@pytest.mark.parametrize(
    ("role", "elsewhere"), [("api", False), ("worker", True), ("maintenance", True)]
)
def test_only_this_api_s_own_open_project_is_not_elsewhere(
    tmp_path: Path, role: str, elsewhere: bool
) -> None:
    from ghsci.storage.project_lease import owned_elsewhere

    path = tmp_path / "project.duckdb"
    assert not owned_elsewhere(path)
    with ProjectDbLease(path, role=role):
        assert owned_elsewhere(path) is elsewhere


def test_a_project_being_handed_to_a_worker_is_elsewhere(tmp_path: Path) -> None:
    """The claim carries this process's pid while the worker holds it."""
    from ghsci.storage.project_lease import ProjectDbHandoff, owned_elsewhere

    path = tmp_path / "project.duckdb"
    with ProjectDbLease(path, role="api"), ProjectDbHandoff(path):
        assert owned_elsewhere(path)
