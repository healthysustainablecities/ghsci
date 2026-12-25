"""SQLite adapter for the global control plane (ADR 0003).

``sqlite3`` imports are confined to this package, mirroring the ``TID251`` ban
that keeps ``duckdb`` inside ``storage/duckdb``. Everything above the storage
layer depends on the repository protocols in ``storage/interfaces``, never on
either driver.
"""

from __future__ import annotations
