"""The Postgres storage adapter (ADR 0007 / 0008 P1).

Complete: every port the DuckDB baseline exposes is a real repository here,
and the contract suite runs green against both engines. Conformance is the
measure — the ``[postgres]`` leg of ``tests/contract`` — not a skip count.
"""

from __future__ import annotations

from ghsci_server.storage_postgres.backend import PostgresBackend

__all__ = ["PostgresBackend"]
