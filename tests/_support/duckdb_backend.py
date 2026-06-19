"""Ephemeral DuckDB test backend — the single home for test backend construction.

Per ``docs/adr/0001-eliminate-in-memory-storage-adapter.md``: tests run against a
real, function-scoped, temp-file DuckDB (not a hand-rolled in-memory fake). Every
tier builds its backend through :func:`duckdb_backend` instead of re-inlining the
``DeploymentConfig`` + open/close dance, so the construction lives in exactly one
place. The backend (and its cached per-project handles) is closed on context exit.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend


@contextmanager
def duckdb_backend(tmp_path: Path | Any) -> Iterator[DuckdbBackend]:
    """Yield a fresh DuckDB backend rooted under ``tmp_path``, closed on exit."""
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    try:
        yield backend
    finally:
        backend.close()
