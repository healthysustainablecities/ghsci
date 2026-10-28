"""A wipe stops serving the wiped phase and every phase built on it.

A project reset deletes ``artifacts/`` (report PDFs included); clearing all
indicator results removes what the reports were built from. Before, both
invalidated a hard-coded list that stopped at ``indicator_computation``, so
``report_generation`` stayed current and the workspace listed PDFs that 404'd.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from ghsci.api.maintenance_service import invalidate_from, reset_project_data
from ghsci.storage.ids import ProjectId


class _Outputs:
    def __init__(self) -> None:
        self.invalidated: list[tuple[str, str]] = []

    def invalidate_current(
        self, project_id: str, scenario_key: str, phase_key: str, **kwargs: Any
    ) -> None:
        self.invalidated.append((phase_key, kwargs["reason"]))


def test_a_project_reset_stops_serving_its_reports() -> None:
    outputs = _Outputs()
    backend = SimpleNamespace(reset_project=lambda _pid: None)

    reset_project_data(
        backend,  # type: ignore[arg-type]
        SimpleNamespace(phase_output=outputs),
        ProjectId(uuid4()),
    )

    assert outputs.invalidated == [
        ("data_preparation", "project_reset"),
        ("indicator_computation", "project_reset"),
        ("report_generation", "project_reset"),
    ]


def test_clearing_indicator_results_stops_serving_the_reports_built_on_them() -> None:
    outputs = _Outputs()

    invalidate_from(
        SimpleNamespace(phase_output=outputs),
        str(uuid4()),
        "indicator_computation",
        now=datetime.now(UTC),
        reason="results_deleted",
    )

    assert outputs.invalidated == [
        ("indicator_computation", "results_deleted"),
        ("report_generation", "results_deleted"),
    ]
