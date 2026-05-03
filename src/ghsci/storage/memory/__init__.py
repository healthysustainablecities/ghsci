"""In-memory storage adapter (Tier 3 contract tests, M2+ unit tests).

In M0 this module is a stub — repository classes exist with all
declared methods raising ``NotImplementedError``. The harness lets
the contract test suite parameterize over ``backend in
["duckdb", "memory"]`` from PR #1, even before any real method
implementations arrive.

Lifecycle:

- M0: stub classes; all methods raise ``NotImplementedError``.
- M2: method shapes added (Pydantic-typed args + return types) per
  the storage ports defined in ``src/ghsci/storage/interfaces/``.
- M4: real implementations land; contract suite goes green on the
  ``memory`` backend.

The ``memory`` backend is the lightweight alternative for tests that
don't need a real DuckDB file. It is **not** a v1 production backend
choice — production deployments use DuckDB per
``docs/architecture/02_DATABASE_ARCHITECTURE.md``.
"""

from ghsci.storage.memory.backend import MemoryBackend, MemoryProjectBackend

__all__ = ["MemoryBackend", "MemoryProjectBackend"]
