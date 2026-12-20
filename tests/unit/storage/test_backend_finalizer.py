"""A DuckdbBackend nobody closed is closed when collected, without ever waiting.

The collector runs ``__del__`` on whichever thread happens to trigger it, the
API's event loop among them. ``close()`` waits for the process-wide DuckDB lock,
so a finalizer that closed inline froze the loop for as long as any query held
the lock: ``/health`` stopped answering in CI while a test held it.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.duckdb.transactions import serialization_lock

pytestmark = pytest.mark.unit


def _deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


def test_a_collected_backend_never_waits_for_the_duckdb_lock(tmp_path: Path) -> None:
    held = [DuckdbBackend(_deployment(tmp_path))]
    collected = threading.Event()

    def drop_the_last_reference() -> None:
        held.clear()  # refcount zero: __del__ runs here, on this thread
        collected.set()

    with serialization_lock():
        threading.Thread(target=drop_the_last_reference, daemon=True).start()
        assert collected.wait(5), "__del__ waited for the DuckDB lock"

    # With the lock free, the close it put off runs and lets the files go.
    deadline = time.monotonic() + 10
    while True:
        try:
            DuckdbBackend(_deployment(tmp_path)).close()
            break
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)
