"""The execution bound's meaning depends on the engine; the clamp states it.

On DuckDB the limiter is a worker-thread cap over a process-global serializer.
On a server backend the pool's ``max_size`` is the true ceiling: slots above it
add no parallelism, they become waits inside the pool where the gate's
admission timeout cannot see them — a request can then wait past its admission
deadline invisibly instead of getting the 503 the gate exists to give.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghsci.settings.deployment import DeploymentConfig

pytestmark = pytest.mark.unit


def _deployment(tmp_path: Path, **storage: Any) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "server": {"db_max_concurrent_execution": 8},
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "u"),
                **storage,
            },
        }
    )


def test_duckdb_keeps_the_configured_execution_bound(tmp_path: Path) -> None:
    from ghsci.api import create_app_from_deployment

    app = create_app_from_deployment(_deployment(tmp_path))
    assert app.state.db_gate.snapshot["max_concurrent_execution"] == 8


def test_a_server_backend_clamps_execution_to_the_pool(tmp_path: Path) -> None:
    """Pool of 3 → at most 3 executing, however large the configured bound.
    Built through the same wiring production uses, not by poking the gate."""
    import os

    dsn = os.environ.get("GHSCI_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("GHSCI_TEST_POSTGRES_DSN is not set")
    import ghsci_server
    from ghsci.api import create_app_from_deployment
    from tests._support.backends import _unique_schema

    ghsci_server.register_edition()
    deployment = _deployment(
        tmp_path,
        backend="postgres",
        dsn=dsn,
        # Per test, not a fixed name: CI runners share one database.
        schema_name=_unique_schema(tmp_path),
        pool={"max_size": 3},
    )
    app = create_app_from_deployment(deployment)
    try:
        assert app.state.db_gate.snapshot["max_concurrent_execution"] == 3
    finally:
        app.state.backend.drop_schemas()
        app.state.backend.close()
