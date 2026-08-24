"""Which storage backends the contract tier runs against.

The contract suite is the conformance suite: it asserts behaviour of the ports in
``ghsci/storage/interfaces/``, not of any one adapter. Binding it to a single
adapter meant "the contracts pass" and "DuckDB passes" were the same statement,
so a second adapter would have had nothing to be checked against — and the
config switch that selects one (``StorageSettings.backend``) would have been a
promise no test kept.

Adding a backend is one entry in ``CONTRACT_BACKENDS`` plus one branch in
``open_backend``. Everything else — 727 contract tests — comes along.

An adapter that needs a service the machine does not have SKIPS rather than
fails: a contributor without a PostGIS server still gets a meaningful contract
run, and CI decides coverage by what it provisions. A skip is visible in the
summary; a silently-absent parameter is not.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from ghsci.settings import DeploymentConfig

# The backends every contract test is parametrised over. Test ids gain a
# ``[duckdb]``-style suffix, which is how a run states what it actually covered.
CONTRACT_BACKENDS: tuple[str, ...] = ("duckdb",)


@contextmanager
def open_backend(kind: str, tmp_path: Path | Any) -> Iterator[Any]:
    """Yield a fresh, function-scoped backend of ``kind``, closed on exit.

    Per ADR 0001 this is a real backend over temp storage, never an in-memory
    fake: a fake proves the fake conforms.
    """
    if kind == "duckdb":
        from ghsci.storage.duckdb import DuckdbBackend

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
        return

    pytest.skip(f"no test harness for storage backend {kind!r}")
