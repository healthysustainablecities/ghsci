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
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests._support.geotiff import tiny_geotiff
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


def _outside(tmp_path: Path, _uploads: Path) -> Path:
    outside = tmp_path / "outside.tif"
    outside.write_bytes(tiny_geotiff())
    return outside


def _leaf_symlink(tmp_path: Path, uploads: Path) -> Path:
    """The classic escape: a link inside the sandbox pointing out of it. Refused
    by the ``O_NOFOLLOW`` open on the leaf, so swapping the target between
    validation and read cannot redirect anything."""
    secret = tmp_path / "secret.tif"
    secret.write_bytes(tiny_geotiff())
    link = uploads / "link.tif"
    link.symlink_to(secret)
    return link


def _parent_symlink(tmp_path: Path, uploads: Path) -> Path:
    """Not just the leaf: the walk opens every component with ``O_NOFOLLOW``."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "pop.tif").write_bytes(tiny_geotiff())
    (uploads / "linked").symlink_to(elsewhere, target_is_directory=True)
    return uploads / "linked" / "pop.tif"


def _traversal(_tmp_path: Path, uploads: Path) -> Path:
    """``relative_to`` is purely lexical, so ``<uploads>/../outside.tif`` yields
    parts starting with ``..`` and the openat walk would climb out of the
    sandbox. Traversal is refused outright rather than normalised."""
    return uploads / ".." / "outside.tif"


def _directory(_tmp_path: Path, uploads: Path) -> Path:
    """Rejected on the fstat, before a staged tempfile is created — otherwise a
    directory passed sizing, got a staging file made for it, and failed later as
    a generic 500 with an empty file left behind."""
    a_directory = uploads / "adir.tif"
    a_directory.mkdir()
    return a_directory


def _fifo(_tmp_path: Path, uploads: Path) -> Path:
    """Same guard, the case that would otherwise block forever on read."""
    fifo = uploads / "pipe.tif"
    os.mkfifo(fifo)
    return fifo


def _missing(_tmp_path: Path, uploads: Path) -> Path:
    """Must name itself, not surface as a generic staging error."""
    return uploads / "absent.tif"


# Each source, and what the refusal must mention (any one of them).
_REFUSED: list[tuple[Callable[[Path, Path], Path], tuple[str, ...]]] = [
    (_outside, ("uploads",)),
    (_leaf_symlink, ("symlink",)),
    (_parent_symlink, ("symlink",)),
    (_traversal, ("traversal", "uploads")),
    (_directory, ("regular file",)),
    (_fifo, ("regular file",)),
    (_missing, ("not exist", "absent.tif")),
]


def test_a_source_the_sandbox_refuses_fails_the_phase_and_says_why(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """One project, refused over and over: each run also proves the failed one
    before it did not leave the project blocked."""
    from ghsci.testing import make_population_source

    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    pid = str(uuid4())
    for make, expected in _REFUSED:
        case = make.__name__
        source = make(tmp_path, uploads)
        seed_draft(
            workflow_client,
            pid,
            workflow_config(
                tmp_path,
                population=make_population_source(
                    params={"source_path": str(source), "validate_as_cog": False}
                ),
            ),
        )
        state = run_workflow(workflow_client, pid, **_DATA_PREP)

        assert state["status"] == "failed", f"{case}: the sandbox accepted it: {state}"
        reason = phase_of(state, "data_preparation")["error"] or ""
        assert any(text in reason.lower() for text in expected), f"{case}: {reason!r}"
        staged = list((tmp_path / "staging").glob("staged_*"))
        assert not staged, f"{case}: a staged copy was left: {staged}"


def test_an_accepted_source_leaves_no_staged_copy_behind(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The owner path used to leak: staged copies were unlinked on replay and
    conflict exits but not on a successful run, so every apply left one behind.
    The orchestrator owns their lifetime now and clears them at terminal.

    The run asks for a source check, and that choice is kept on the workflow
    for audit."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(
        workflow_client, pid, source_update_mode="check_for_updates", **_DATA_PREP
    )
    assert state["status"] == "succeeded"

    plane = workflow_client.app.state.control_plane  # type: ignore[attr-defined]
    stored = plane.workflow.get_workflow(state["workflow_run_id"])
    assert stored is not None
    assert stored.source_update_mode == "check_for_updates"

    staged = list((tmp_path / "staging").glob("staged_*"))
    assert not staged, f"a successful run leaked staged copies: {staged}"
