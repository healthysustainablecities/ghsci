"""One project's create or delete must not stall, or kill, another project's work.

A new project's partitions and a deleted project's partitions both need locks on
the tables every project shares. Each waits briefly and then steps aside.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.retrying import RetryPolicy  # noqa: E402
from ghsci.storage.ids import ProjectId  # noqa: E402
from ghsci.storage.interfaces.project_config import (  # noqa: E402
    ProjectInUseError,
    ProjectRecord,
)
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_lock_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema, max_size=6)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _record() -> ProjectRecord:
    pid = ProjectId(uuid4())
    return ProjectRecord(
        id=pid, codename=f"p-{str(pid)[-12:]}", name="p", created_at=datetime.now(UTC)
    )


def _project(backend: Any) -> tuple[ProjectId, Any]:
    record = _record()
    backend.project_anchor.ensure(record)
    return record.id, backend.open_project_backend(record.id)


class _OpenRead:
    """Another project's transaction, held open after one read."""

    def __init__(self, read: Any, unit_of_work: Any) -> None:
        self._reading, self._release = threading.Event(), threading.Event()

        def hold() -> None:
            with unit_of_work():
                read()
                self._reading.set()
                self._release.wait(30)

        self._thread = threading.Thread(target=hold)
        self._thread.start()
        assert self._reading.wait(10)

    def end(self) -> None:
        self._release.set()
        self._thread.join(10)


def _in_thread(call: Any) -> tuple[threading.Thread, dict[str, Any]]:
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["value"] = call()
        except Exception as exc:  # noqa: BLE001 - the outcome is the assertion
            out["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    return thread, out


def test_a_pending_create_does_not_hold_back_another_projects_reads(
    backend: Any,
) -> None:
    _, busy = _project(backend)
    _, third = _project(backend)
    held = _OpenRead(busy.feature.count_current_features_by_type, busy.unit_of_work)
    try:
        create, out = _in_thread(lambda: backend.project_anchor.ensure(_record()))
        time.sleep(0.3)  # the create is now waiting, or between two tries
        started = time.perf_counter()
        third.feature.count_current_features_by_type()
        assert time.perf_counter() - started < 0.5
        assert create.is_alive()
    finally:
        held.end()
    create.join(10)
    assert out == {"value": None}


def test_a_create_that_never_gets_the_lock_answers_busy(
    backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci_server.storage_postgres import project_anchor

    monkeypatch.setattr(
        project_anchor, "_WAIT_FOR_WRITERS", RetryPolicy(max_attempts=1)
    )
    _, busy = _project(backend)
    held = _OpenRead(busy.feature.count_current_features_by_type, busy.unit_of_work)
    try:
        with pytest.raises(ProjectInUseError):
            backend.project_anchor.ensure(_record())
    finally:
        held.end()


def test_a_delete_gives_way_to_another_projects_open_transaction(
    backend: Any,
) -> None:
    _, busy = _project(backend)
    doomed, _ = _project(backend)
    held = _OpenRead(
        lambda: busy.indicator_result.list_values_for_set(uuid4()), busy.unit_of_work
    )
    try:
        delete, out = _in_thread(
            lambda: backend.delete_project_records_if_present(doomed)
        )
        delete.join(5)
        assert isinstance(out.get("error"), ProjectInUseError)
    finally:
        held.end()
    assert backend.delete_project_records_if_present(doomed) is True
