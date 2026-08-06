"""``PhaseOutputMarkerRepository`` port — the project side of publication.

Per ADR 0003 D12. The control plane and a project's analytical database cannot
share a transaction, so publishing a phase output is two commits with a
recoverable gap between them. This port owns the first one.

The marker lives in the *project* database on purpose: that is where the
canonical analytical state is, so a marker can never claim an output the
project did not actually produce. The reverse ordering would allow exactly that,
and the reconciler has no way to detect it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field


class PhaseOutputMarker(BaseModel):
    """One published phase output, as recorded by the project database."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phase_output_id: str
    workflow_run_id: str
    phase_run_id: str
    phase_key: str
    input_fingerprint: str
    scenario_id: str | None = None
    scenario_key: str = ""
    generation: int | None = None
    semantic_fingerprint: str | None = None
    upstream_output_ids_json: list[str] = Field(default_factory=list)
    artifact_manifest_json: dict[str, Any] = Field(default_factory=dict)
    validation_result_json: dict[str, Any] | None = None
    invalidates_json: list[str] = Field(default_factory=list)
    committed_at: datetime | None = None


class PhaseOutputMarkerRepository(Protocol):
    """Append-only record of what this project has published."""

    def commit_marker(self, marker: PhaseOutputMarker) -> PhaseOutputMarker:
        """Record a published output, idempotently on ``phase_run_id``.

        Idempotent because it is retried: a publisher that crashed after this
        commit and before the control-plane one comes back through here. A
        second marker for one phase run would leave the reconciler unable to
        say which output is real.
        """
        ...

    def get_marker(self, phase_run_id: str) -> PhaseOutputMarker | None:
        """The marker for a phase run, if it committed one.

        This is the reconciler's question after a crash: a marker with no
        control-plane output means publication has to be finished, and no
        marker means the task frontier simply resumes.
        """
        ...

    def list_markers_for_workflow(
        self, workflow_run_id: str
    ) -> list[PhaseOutputMarker]:
        """Every marker this workflow committed, oldest first."""
        ...


__all__ = ["PhaseOutputMarker", "PhaseOutputMarkerRepository"]
