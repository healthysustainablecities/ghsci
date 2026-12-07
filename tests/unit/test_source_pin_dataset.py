"""The source a ``SourcePinUnavailable`` names reaches the failure UI as a field."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ghsci.api.routes.incidents import _failed_step
from ghsci.diagnostics import FailureEnvelopeFactory
from ghsci.loaders.pins import SourcePinUnavailable
from ghsci.redaction import Redactor


def _incident(context: dict[str, Any]) -> Any:
    return SimpleNamespace(
        id="i1",
        task_id="t1",
        error_code="unknown_error",
        error_subtype="source_pin_unavailable",
        severity="error",
        retryable=False,
        database_invalidated=False,
        user_message="m",
        technical_summary="s",
        diagnostic_context=context,
    )


_TASK = SimpleNamespace(id="t1", node_ref="derived.gtfs.download", error=None)


@pytest.mark.unit
def test_the_dataset_lands_in_the_diagnostic_context(tmp_path: Path) -> None:
    exc = SourcePinUnavailable("Transit timetable f-1", "the pinned copy is gone")

    envelope = FailureEnvelopeFactory(
        redactor=Redactor(tmp_path), runtime_manifest=lambda: {}
    ).from_exception(exc, component="loader.gtfs", operation="execute")

    assert envelope.error_subtype == "source_pin_unavailable"
    assert envelope.diagnostic_context["dataset"] == "Transit timetable f-1"


@pytest.mark.unit
def test_a_failed_step_carries_the_dataset_its_incident_names() -> None:
    step = _failed_step(_TASK, _incident({"dataset": "OpenStreetMap extract"}))

    assert step.dataset == "OpenStreetMap extract"


@pytest.mark.unit
@pytest.mark.parametrize("context", [{}, {"dataset": 3}])
def test_a_failed_step_without_a_named_dataset_has_none(
    context: dict[str, Any],
) -> None:
    assert _failed_step(_TASK, _incident(context)).dataset is None
    assert _failed_step(_TASK, None).dataset is None
