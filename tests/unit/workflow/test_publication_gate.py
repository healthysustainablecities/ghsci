"""Tier 2 — the publication gate reads durable rows, required tasks only.

This callable decides whether descendants unlock. It must veto a failed
required task, wave through failed optional ones (ADR D6), and refuse a
phase with no execution record at all.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from ghsci.workflow.publication import validate_required_tasks

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class _Task:
    task_key: str
    required: bool
    status: str


class _Workflows:
    def __init__(self, tasks: list[_Task]) -> None:
        self._tasks = tasks

    def list_tasks(self, phase_run_id: str) -> list[_Task]:
        return self._tasks


@dataclass(frozen=True)
class _Phase:
    id: str = "phase-1"


def test_failed_optional_tasks_do_not_block_publication() -> None:
    result = validate_required_tasks(
        _Workflows(
            [
                _Task("region", True, "succeeded"),
                _Task("walkability", False, "succeeded"),
                _Task("bikeability", False, "failed"),
            ]
        ),
        _Phase(),  # type: ignore[arg-type]
    )
    assert result == {"required_tasks": 1, "succeeded_tasks": 2}


def test_a_failed_required_task_vetoes_publication() -> None:
    with pytest.raises(RuntimeError, match="required tasks did not succeed: region"):
        validate_required_tasks(
            _Workflows(
                [
                    _Task("region", True, "failed"),
                    _Task("walkability", False, "succeeded"),
                ]
            ),
            _Phase(),  # type: ignore[arg-type]
        )


def test_a_phase_with_no_tasks_cannot_publish() -> None:
    with pytest.raises(RuntimeError, match="no task execution record"):
        validate_required_tasks(_Workflows([]), _Phase())  # type: ignore[arg-type]
