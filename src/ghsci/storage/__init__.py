"""GHSCI v2 storage layer (port-and-adapter pattern).

Per `docs/architecture/03_STORAGE_ABSTRACTION.md`:

- ``interfaces/`` — Pydantic-typed repository ``Protocol`` definitions.
  Domain code depends only on these.
- ``duckdb/`` — DuckDB adapters for every port. DuckDB is the single v1
  persistence backend; Tier 3 contract tests run against it directly (see
  ``docs/adr/0001-eliminate-in-memory-storage-adapter.md``).
- ``manager.py`` — ``StorageManager`` that owns backend selection,
  connection lifecycle, transaction scopes.
"""
