"""DuckDB storage adapter (M4) and migration runner (M3).

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "DuckDB
requirements (v1)": this is the only directory legally permitted to
``import duckdb`` (enforced by the ruff TID251 banned-import rule
configured in ``pyproject.toml``). Domain code talks to repositories
via the Protocols in ``ghsci.storage.interfaces``; only the adapter
inside this package touches the DuckDB driver directly.
"""

from ghsci.storage.duckdb.backend import DuckdbBackend, DuckdbProjectBackend
from ghsci.storage.duckdb.connection import open_connection, open_in_memory
from ghsci.storage.duckdb.migrations import (
    MigrationChecksumMismatch,
    MigrationError,
    MigrationRunner,
)
from ghsci.storage.duckdb.project_config import DuckdbProjectConfigRepository

__all__ = [
    "DuckdbBackend",
    "DuckdbProjectBackend",
    "DuckdbProjectConfigRepository",
    "MigrationChecksumMismatch",
    "MigrationError",
    "MigrationRunner",
    "open_connection",
    "open_in_memory",
]
