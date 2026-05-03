"""GHSCI v2 storage layer (port-and-adapter pattern).

Per `docs/architecture/03_STORAGE_ABSTRACTION.md`:

- ``interfaces/`` — Pydantic-typed repository ``Protocol`` definitions
  (lands in M2). Domain code depends only on these.
- ``duckdb/`` — DuckDB adapters for every port (lands in M4).
- ``memory/`` — in-memory adapters for every port (lands progressively
  M0 stub → M2 method shapes → M4 real implementations). Used by Tier 3
  contract tests parameterized over ``backend in ["duckdb", "memory"]``.
- ``manager.py`` — ``StorageManager`` that owns backend selection,
  connection lifecycle, transaction scopes (lands in M2).

The legacy storage code at ``src/ghsci/spatial/storage/`` is deleted
in M4 once the DuckDB adapters land.
"""
