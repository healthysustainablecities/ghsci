"""The freshness fingerprints shared across the launch boundary.

Produced by ``api.analysis_state.compute_fingerprints`` (from the draft
config) and consumed by ``workflow.freshness.desired_fingerprints`` (compared
against the persisted phase-output markers). It lives here — not in either
consumer — because it is the one type both sides of the api/workflow boundary
must agree on, and parking it in ``api`` forced ``workflow`` to import the
HTTP package for a two-field model.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class AnalysisFingerprints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    map_layers: str
    indicators: str
    reports: str = ""
    """The indicators' digest with the report's own inputs (its settings, the
    project's name and authors)."""


__all__ = ["AnalysisFingerprints"]
