"""Tier 4 — a phase launch must not 500 the request that was already reading.

``close_project_backend`` takes the database away from any statement executing on
a per-thread cursor. DuckDB raises ``ConnectionException`` there, which is neither
a fatal nor a lock, so it used to escape the classifier untyped and surface as an
unexplained 500 to whoever happened to be looking at the map at that instant.

The window is milliseconds and the operation is about to succeed anyway — which is
exactly why a 500 is the wrong answer. It is also why the fix is a classification,
not a drain: draining the DB gate before the close would deadlock, because the
launcher itself can be running inside a gate slot.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.duckdb.connection import classify_duckdb_error
from ghsci.storage.errors import DbConnectionClosedError
from ghsci.storage.ids import ProjectId

pytestmark = pytest.mark.integration


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[DuckdbBackend]:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    instance = DuckdbBackend(deployment)
    try:
        yield instance
    finally:
        instance.close()


def test_a_read_caught_by_the_handover_is_typed_not_fatal(
    backend: DuckdbBackend,
) -> None:
    """The regression, driven through a real cached handle.

    A reader thread is mid-query on its own cursor when the launcher closes the
    project handle. It must come back as the retryable 409 family, and the
    instance must NOT be poisoned — the close was deliberate, not damage.
    """
    project_id = ProjectId(uuid4())
    project = backend.open_project_backend(project_id)
    connection = project._con  # noqa: SLF001 — the point is the cursor layer

    connection.execute("CREATE TABLE probe(x INT)")
    connection.execute("INSERT INTO probe VALUES (1)")

    started = threading.Event()
    outcome: dict[str, BaseException | str] = {}

    def read_until_it_breaks() -> None:
        started.set()
        try:
            for _ in range(200_000):
                connection.execute("SELECT count(*) FROM probe")
            outcome["result"] = "never closed"
        except BaseException as exc:  # noqa: BLE001 - classifying it is the test
            outcome["error"] = exc

    reader = threading.Thread(target=read_until_it_breaks)
    reader.start()
    started.wait(timeout=5)
    backend.close_project_backend(project_id)
    reader.join(timeout=30)

    error = outcome.get("error")
    if error is None:
        pytest.skip("the reader finished before the handover landed")

    assert isinstance(error, DbConnectionClosedError), (
        f"a handover must not surface as {type(error).__name__}; that is the "
        "unexplained 500 this classification exists to remove"
    )
    # 409, not 500: the honest answer is "ask again", and the next request gets it.
    assert error.status == 409
    assert error.code == "db_connection_closed"


def test_the_classifier_ranks_a_close_below_a_real_fatal() -> None:
    """Ordering matters more than the verdict itself.

    A genuine fatal whose chain happens to mention a closed connection must stay
    fatal — downgrading one to a retryable 409 would keep a poisoned instance in
    service and lose the reason it died.
    """
    import duckdb

    assert classify_duckdb_error(duckdb.ConnectionException("closed")) == "closed"

    fatal = duckdb.FatalException("database has been invalidated")
    try:
        try:
            raise duckdb.ConnectionException("Connection already closed!")
        except duckdb.ConnectionException:
            raise fatal from None
    except duckdb.FatalException as exc:
        assert classify_duckdb_error(exc) == "invalidated"


def test_a_closed_connection_is_retryable_in_the_incident_record(
    tmp_path: Path,
) -> None:
    """It has to reach the retry machinery as transient, like a lock.

    `diagnostics` is the single source of retryability; a 409 that records itself
    as permanent would be a taxonomy that disagrees with itself.
    """
    from ghsci.diagnostics import FailureEnvelopeFactory
    from ghsci.redaction import Redactor

    factory = FailureEnvelopeFactory(
        redactor=Redactor(tmp_path), runtime_manifest=lambda: {"duckdb": "1.5.5"}
    )
    envelope = factory.from_exception(
        DbConnectionClosedError("closed mid-statement"),
        component="storage",
        operation="read",
    )
    assert envelope.retryable is True
    assert envelope.error_code == "db_connection_closed"


def test_a_lock_conflict_carries_its_holder_into_the_incident(
    tmp_path: Path,
) -> None:
    """The context a StorageError gathered must survive into the record.

    "db_locked" alone tells an operator what happened but not who to look at;
    the holder PID is the difference between a report and a diagnosis.
    """
    from ghsci.diagnostics import FailureEnvelopeFactory
    from ghsci.redaction import Redactor
    from ghsci.storage.errors import DbLockedError

    factory = FailureEnvelopeFactory(
        redactor=Redactor(tmp_path), runtime_manifest=lambda: {"duckdb": "1.5.5"}
    )
    envelope = factory.from_exception(
        DbLockedError(
            "locked", context={"holder_pid": 4711, "holder_process": "/x/py"}
        ),
        component="storage",
        operation="open",
    )
    assert envelope.retryable is True
    assert envelope.diagnostic_context.get("holder_pid") == 4711
