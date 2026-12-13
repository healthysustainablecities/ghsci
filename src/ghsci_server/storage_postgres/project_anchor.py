"""Postgres ``ProjectAnchor`` — the ``projects`` row the data tables reference."""

from __future__ import annotations

from ghsci.storage.interfaces.project_config import ProjectRecord
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._partitions import create_project_partitions


class PostgresProjectAnchor:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    def ensure(self, record: ProjectRecord) -> None:
        with self._connections.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO projects (id, codename, name, owner_id) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET codename = EXCLUDED.codename, "
                "name = EXCLUDED.name, owner_id = EXCLUDED.owner_id",
                (record.id, record.codename, record.name, record.owner_id),
            )
            # Before any curated row can exist (a row in the DEFAULT partition
            # would make the project's own partition impossible later; 0011).
            create_project_partitions(conn, record.id)
