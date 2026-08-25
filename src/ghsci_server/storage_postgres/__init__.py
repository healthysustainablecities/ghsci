"""The Postgres storage adapter (ADR 0007 / 0008 P1).

Built in slices, and honest about which. `PostgresBackend` exposes the global
repositories that exist and raises :class:`NotImplementedTier` for the rest; the
contract harness turns that into a precise skip, so the SKIP COUNT stays the
measure of remaining work rather than becoming a wall of red.
"""

from __future__ import annotations

from ghsci_server.storage_postgres.backend import NotImplementedTier, PostgresBackend

__all__ = ["NotImplementedTier", "PostgresBackend"]
