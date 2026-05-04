"""In-memory storage adapter — all 15 per-project ports + 1 global
port have real implementations as of M4 slice 7.

Used by the Tier 3 contract suite (parametrized over
``[memory, duckdb]``) and by unit tests that don't need a real
DuckDB file. Production deployments use DuckDB per
``docs/architecture/02_DATABASE_ARCHITECTURE.md``.
"""

from ghsci.storage.memory.backend import MemoryBackend, MemoryProjectBackend

__all__ = ["MemoryBackend", "MemoryProjectBackend"]
