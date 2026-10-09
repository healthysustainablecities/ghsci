"""Tier 1 — which running worker locks the API out of a project's database.

On DuckDB any worker subprocess holds the project file read-write and DuckDB
refuses a second process. On Postgres reads are served beside a writing
worker, so only data preparation (which rewrites the canonical rows) keeps
readers out; an indicator run must not blank the layers data preparation has
just published.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.project_db import project_db_locked

pytestmark = pytest.mark.unit


def _request(*, phase_key: str | None, tracked: bool, backend: str | None) -> Any:
    phase = (
        SimpleNamespace(id=str(uuid4()), phase_key=phase_key, status="running")
        if phase_key
        else None
    )
    workflow = SimpleNamespace(
        find_active_workflow=lambda *_a: SimpleNamespace(id="w") if phase else None,
        list_phases=lambda _id: [phase] if phase else [],
    )
    state = SimpleNamespace(
        control_plane=SimpleNamespace(workflow=workflow),
        worker_supervisor=SimpleNamespace(is_tracked=lambda _id: tracked),
        deployment=(
            SimpleNamespace(storage=SimpleNamespace(backend=backend))
            if backend
            else None
        ),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.parametrize(
    ("phase_key", "backend", "locked"),
    [
        ("data_preparation", "duckdb", True),
        ("indicator_computation", "duckdb", True),
        ("data_preparation", "postgres", True),
        ("indicator_computation", "postgres", False),
    ],
)
def test_a_worker_locks_reads_only_where_the_engine_needs_it(
    phase_key: str, backend: str, locked: bool
) -> None:
    request = _request(phase_key=phase_key, tracked=True, backend=backend)

    assert project_db_locked(request, uuid4()) is locked


def test_an_in_process_phase_never_locks_reads() -> None:
    request = _request(phase_key="data_preparation", tracked=False, backend="duckdb")

    assert project_db_locked(request, uuid4()) is False


def test_nothing_running_never_locks_reads() -> None:
    assert (
        project_db_locked(
            _request(phase_key=None, tracked=True, backend="duckdb"), uuid4()
        )
        is False
    )


def test_an_unknown_engine_keeps_the_lock() -> None:
    request = _request(phase_key="indicator_computation", tracked=True, backend=None)

    assert project_db_locked(request, uuid4()) is True
