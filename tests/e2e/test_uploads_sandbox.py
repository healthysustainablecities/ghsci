"""Tier 5 — the uploads sandbox, over the workflow path.

`stage_source_file` is the trust boundary for every client-supplied source
file: it refuses anything outside `uploads_dir`, refuses a symlink anywhere on
the path, refuses traversal components and non-regular files, and copies the
bytes into the API's own staging directory so a later read cannot be redirected.

These are the cases that used to hang off the retired apply endpoint. They
matter more than most of that module, because what they guard is a TOCTOU
window rather than a status code — so they are ported rather than folded into
the general workflow tests, and each one names the escape it blocks.

Where the refusal surfaces has moved. Validation runs when the phase is
launched, inside the thunk that builds the job, so the workflow is accepted and
its data-preparation phase fails carrying the reason.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    phase_of,
    run_workflow,
    seed_draft,
    workflow_config,
)

pytestmark = pytest.mark.e2e

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}


def _reject_reason(client: TestClient, tmp_path: Path, source_path: str | Path) -> str:
    """Point the population source at ``source_path`` and return why the phase
    refused it. Fails loudly if it did not refuse."""
    from ghsci.testing import make_population_source

    pid = str(uuid4())
    seed_draft(
        client,
        pid,
        workflow_config(
            tmp_path,
            population=make_population_source(
                params={"source_path": str(source_path), "validate_as_cog": False}
            ),
        ),
    )
    state = run_workflow(client, pid, **_DATA_PREP)
    assert state["status"] == "failed", f"the sandbox accepted {source_path!r}: {state}"
    error = phase_of(state, "data_preparation")["error"] or ""
    assert error, f"the phase failed without saying why: {state}"
    return error


def test_a_source_outside_the_uploads_root_is_refused(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.tif"
    outside.write_bytes(b"not yours")

    reason = _reject_reason(workflow_client, tmp_path, outside)

    assert "uploads" in reason.lower(), reason


def test_a_symlink_at_the_leaf_is_refused(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """The classic escape: a link inside the sandbox pointing out of it.

    Refused by the `O_NOFOLLOW` open on the leaf, so swapping the target
    between validation and read cannot redirect anything.
    """
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "secret.tif"
    outside.write_bytes(b"not yours")
    link = uploads / "link.tif"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(outside)

    reason = _reject_reason(workflow_client, tmp_path, link)

    assert "symlink" in reason.lower(), reason


def test_a_symlinked_parent_directory_is_refused(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """Not just the leaf. The walk opens every component with `O_NOFOLLOW`, so
    a swapped parent directory cannot redirect the read either."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(exist_ok=True)
    (elsewhere / "pop.tif").write_bytes(b"not yours")
    linked_dir = uploads / "linked"
    if linked_dir.exists() or linked_dir.is_symlink():
        linked_dir.unlink()
    linked_dir.symlink_to(elsewhere, target_is_directory=True)

    reason = _reject_reason(workflow_client, tmp_path, linked_dir / "pop.tif")

    assert "symlink" in reason.lower(), reason


def test_a_traversal_component_is_refused(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """`relative_to` is purely lexical, so `<uploads>/../outside.tif` yields
    parts starting with `..` and the openat walk would climb out of the
    sandbox. Traversal is refused outright rather than normalised."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (tmp_path / "outside.tif").write_bytes(b"not yours")

    reason = _reject_reason(workflow_client, tmp_path, uploads / ".." / "outside.tif")

    assert "traversal" in reason.lower() or "uploads" in reason.lower(), reason


def test_a_directory_is_refused_before_anything_is_staged(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """Non-regular files are rejected on the fstat, before a staged tempfile is
    created — otherwise a directory passed sizing, got a staging file made for
    it, and failed later as a generic 500 with an empty file left behind."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    a_directory = uploads / "adir"
    a_directory.mkdir(exist_ok=True)

    reason = _reject_reason(workflow_client, tmp_path, a_directory)

    assert "regular file" in reason.lower(), reason
    staged = list((tmp_path / "staging").glob("staged_*"))
    assert not staged, f"a staged copy was created for a directory: {staged}"


def test_a_fifo_is_refused(workflow_client: TestClient, tmp_path: Path) -> None:
    """Same guard, the case that would otherwise block forever on read."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    fifo = uploads / "pipe.tif"
    if not fifo.exists():
        os.mkfifo(fifo)

    reason = _reject_reason(workflow_client, tmp_path, fifo)

    assert "regular file" in reason.lower(), reason


def test_a_missing_source_fails_loudly(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """A path that simply is not there must name itself, not surface as a
    generic staging error."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)

    reason = _reject_reason(workflow_client, tmp_path, uploads / "absent.tif")

    assert "not exist" in reason.lower() or "absent.tif" in reason, reason


def test_an_accepted_source_leaves_no_staged_copy_behind(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The owner path used to leak: staged copies were unlinked on replay and
    conflict exits but not on a successful run, so every apply left one behind.
    The orchestrator owns their lifetime now and clears them at terminal."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    staged = list((tmp_path / "staging").glob("staged_*"))
    assert not staged, f"a successful run leaked staged copies: {staged}"
