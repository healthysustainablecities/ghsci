"""Tier 3 — ``PhaseOutputMarkerRepository`` contract.

The project side of cross-database publication (ADR 0003 D12). Publishing spans
two commits — this marker, then the control-plane transaction — and the marker
is what makes the gap between them recoverable rather than silent.

Only two behaviours matter, and both are about crash recovery:

* committing twice is committing once, because a publisher that crashed after
  this commit retries through here;
* a marker is findable by phase run, because that is the question the
  reconciler asks — "did this phase publish, and does the control plane know?"
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarker
from tests._support.backends import open_backend, open_project

pytestmark = pytest.mark.contract


@pytest.fixture
def repo(backend_kind: str, tmp_path: Any) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as backend:
        project = open_project(backend).backend
        yield project.phase_output_marker


def _marker(
    *,
    phase_run_id: str | None = None,
    workflow_run_id: str | None = None,
    phase_key: str = "data_preparation",
    output_id: str | None = None,
) -> PhaseOutputMarker:
    return PhaseOutputMarker(
        phase_output_id=output_id or str(uuid4()),
        workflow_run_id=workflow_run_id or str(uuid4()),
        phase_run_id=phase_run_id or str(uuid4()),
        phase_key=phase_key,
        input_fingerprint="fp-1",
        semantic_fingerprint="sem-1",
        artifact_manifest_json={"files": ["region.parquet"]},
    )


def test_commit_round_trips_every_field(repo: Any) -> None:
    written = repo.commit_marker(_marker())
    got = repo.get_marker(written.phase_run_id)

    assert got is not None
    assert got.phase_output_id == written.phase_output_id
    assert got.phase_key == "data_preparation"
    assert got.input_fingerprint == "fp-1"
    assert got.semantic_fingerprint == "sem-1"
    assert got.artifact_manifest_json == {"files": ["region.parquet"]}
    # Written by the database: the marker records when THIS database durably
    # accepted the output, not when the control plane thought it did.
    assert got.committed_at is not None
    assert got.committed_at.tzinfo is not None


def test_committing_twice_keeps_the_first_marker(repo: Any) -> None:
    """The crash-and-retry path.

    A second marker for one phase run would leave the reconciler unable to say
    which output is real, so the stored one wins and the retry is a no-op.
    """
    phase_run_id = str(uuid4())
    first = repo.commit_marker(_marker(phase_run_id=phase_run_id))
    second = repo.commit_marker(_marker(phase_run_id=phase_run_id))

    assert second.phase_output_id == first.phase_output_id
    stored = repo.get_marker(phase_run_id)
    assert stored is not None and stored.phase_output_id == first.phase_output_id


def test_no_marker_means_publication_never_started(repo: Any) -> None:
    """The reconciler's other branch: nothing to finish, resume the frontier."""
    assert repo.get_marker(str(uuid4())) is None
