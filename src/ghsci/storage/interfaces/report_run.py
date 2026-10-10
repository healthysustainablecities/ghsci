"""``ReportRunRepository`` — ``curated.report_definition`` / ``curated.report_run``
(migration 0008).

``report_definition`` names a kind of report (``spatial``); ``report_run`` is
one rendering of it in one language: which task made it, from which config
snapshot and indicator result sets, and the file it produced (a
``catalog.file_asset`` row, zone ``report``). The report phase writes a run as
``running`` before it renders and settles it afterwards; the API lists the
succeeded ones. Backend handle is project-scoped.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

ReportRunStatus = Literal["running", "succeeded", "failed", "cancelled"]


class ReportRun(BaseModel):
    """One rendering of a report in one language."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    report_slug: str
    task_run_id: str
    config_snapshot_id: str
    language: str
    status: ReportRunStatus
    started_at: datetime
    parameters_json: dict[str, Any] = {}
    """How it was made: the template, the data generation, the revision."""
    sources_json: dict[str, Any] = {}
    """What it was made from, beyond the results (e.g. the frozen imagery)."""
    indicator_result_set_ids: list[str] = []
    output_asset_id: str | None = None
    error: str | None = None
    completed_at: datetime | None = None


class ReportRunRepository(Protocol):
    def ensure_definition(self, slug: str, name: str, languages: list[str]) -> None:
        """Register the report kind (a run's ``report_slug`` must name one)."""
        ...

    def record_run(self, run: ReportRun) -> None:
        """Write a run, or settle one already written (same ``id``)."""
        ...

    def get_run(self, run_id: str) -> ReportRun | None: ...

    def list_runs(self, *, status: ReportRunStatus | None = None) -> list[ReportRun]:
        """Newest first."""
        ...


__all__ = ["ReportRun", "ReportRunRepository", "ReportRunStatus"]
