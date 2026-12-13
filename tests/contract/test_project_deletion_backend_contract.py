"""Tier 3 — resumable-deletion primitives contract.

The durable deletion service (``ghsci.api.deletion_service``) drives five
backend primitives one stage at a time and replays any stage after a crash, so
each one must treat an absent target as success. This is the conformance test
the review found missing: the DuckDB implementations were covered by
integration tests only, and the Postgres adapter shipped without the surface at
all — invisible to a contract suite that never exercised it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId
from tests._support.backends import open_backend, open_project


@pytest.fixture
def backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b


def test_every_primitive_treats_a_never_existing_project_as_done(
    backend: Any,
) -> None:
    ghost = ProjectId(uuid4())
    with backend.exclusive_project_files(ghost):
        assert backend.delete_project_records_if_present(ghost) is False
    with backend.exclusive_project_files(ghost):
        backend.remove_project_storage_if_present(ghost)
    backend.remove_project_directory_if_present(ghost)
    assert backend.verify_project_absent(ghost) == []


def test_the_stage_sequence_deletes_everything_and_verifies_clean(
    backend: Any, backend_kind: str
) -> None:
    fixture = open_project(backend)
    pid = fixture.project_id
    # Durable artifacts on disk, so the storage stage has real work on every
    # engine (Postgres keeps rows in shared tables; its files are artifacts).
    artifacts = backend.project_lifecycle.artifacts_dir(pid)
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "report.txt").write_text("x")

    before = backend.verify_project_absent(pid)
    # Only Postgres holds a projects row (its anchor); DuckDB's projects live
    # in the control plane alone.
    assert ("projects row" in before) is (backend_kind == "postgres")
    assert "artifacts directory" in before

    with backend.exclusive_project_files(pid):
        assert backend.delete_project_records_if_present(pid) is (
            backend_kind == "postgres"
        )
    with backend.exclusive_project_files(pid):
        backend.remove_project_storage_if_present(pid)
    backend.remove_project_directory_if_present(pid)

    assert backend.verify_project_absent(pid) == []
    assert not artifacts.exists()
    assert not backend.project_lifecycle.project_dir(pid).exists()


def test_replaying_every_stage_after_completion_is_idempotent(
    backend: Any, backend_kind: str
) -> None:
    fixture = open_project(backend)
    pid = fixture.project_id

    with backend.exclusive_project_files(pid):
        assert backend.delete_project_records_if_present(pid) is (
            backend_kind == "postgres"
        )
        # A crash-replay of the same stage: already-gone rows are success.
        assert backend.delete_project_records_if_present(pid) is False
    with backend.exclusive_project_files(pid):
        backend.remove_project_storage_if_present(pid)
        backend.remove_project_storage_if_present(pid)
    backend.remove_project_directory_if_present(pid)
    backend.remove_project_directory_if_present(pid)
    assert backend.verify_project_absent(pid) == []


def test_verify_names_surviving_runs(backend: Any, backend_kind: str) -> None:
    """`verify_project_absent` reports row remainders specifically, so the
    deletion ledger can record what a failed stage left behind."""
    fixture = open_project(backend)
    pid = fixture.project_id
    remainder = backend.verify_project_absent(pid)
    assert ("projects row" in remainder) is (backend_kind == "postgres")
