"""Ephemeral DuckDB test backend, for tiers that mean DuckDB specifically.

Per ``docs/adr/0001-eliminate-in-memory-storage-adapter.md``: tests run against a
real, function-scoped, temp-file DuckDB (not a hand-rolled in-memory fake).

Construction itself lives in ``tests._support.backends`` so there is still exactly
one place that builds a backend — this is the named DuckDB door onto it, kept for
the unit, integration and e2e tiers. Those need *a* working backend rather than a
conformance sweep, so they are not parametrised and it would be a lie to hand them
something the name does not promise. The contract tier takes the ``backend_kind``
fixture and calls ``open_backend`` instead (``tests/contract/conftest.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tests._support.backends import open_backend


@contextmanager
def duckdb_backend(tmp_path: Path | Any) -> Iterator[Any]:
    """Yield a fresh DuckDB backend rooted under ``tmp_path``, closed on exit."""
    with open_backend("duckdb", tmp_path) as backend:
        yield backend
