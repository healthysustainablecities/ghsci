"""Postgres ``GridRecords``: ``grid`` and ``grid_input`` (ADR 0028), one project's
rows of each."""

from __future__ import annotations

from collections.abc import Collection

from psycopg.types.json import Jsonb

from ghsci.spatial.lattice import Lattice
from ghsci.storage.grid_layers import GridInputRow, GridRow
from ghsci.storage.ids import ProjectId
from ghsci_server.storage_postgres._connection import PostgresConnections


class PostgresGridRecords:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def grid(self) -> GridRow | None:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT crs, transform_json, grid_digest FROM grid "
                "WHERE project_id = %s",
                (self._project_id,),
            ).fetchone()
        if row is None:
            return None
        a, b, c, d, e, f = (float(v) for v in row[1])
        return GridRow(Lattice(row[0], (a, b, c, d, e, f)), row[2])

    def put_grid(self, row: GridRow | None) -> None:
        with self._connections.connection() as conn:
            if row is None:
                conn.execute(
                    "DELETE FROM grid WHERE project_id = %s", (self._project_id,)
                )
                return
            conn.execute(
                "INSERT INTO grid (project_id, crs, transform_json, grid_digest) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (project_id) DO UPDATE SET "
                "crs = EXCLUDED.crs, transform_json = EXCLUDED.transform_json, "
                "grid_digest = EXCLUDED.grid_digest",
                (
                    self._project_id,
                    row.lattice.crs,
                    Jsonb(list(row.lattice.transform)),
                    row.grid_digest,
                ),
            )

    def inputs(self) -> list[GridInputRow]:
        with self._connections.connection() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(GridInputRow._fields)} FROM grid_input "  # noqa: S608 - constant columns
                "WHERE project_id = %s",
                (self._project_id,),
            ).fetchall()
        return [GridInputRow(*row) for row in rows]

    def result_digests(self) -> set[str]:
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT DISTINCT grid_layer_digest FROM indicator_result_set "
                "WHERE project_id = %s AND grid_layer_digest IS NOT NULL",
                (self._project_id,),
            ).fetchall()
        return {digest for (digest,) in rows}

    def put_input(self, row: GridInputRow) -> None:
        facts = [c for c in GridInputRow._fields if c != "attribute_key"]
        with self._connections.connection() as conn:
            conn.execute(
                f"INSERT INTO grid_input (project_id, {', '.join(GridInputRow._fields)}) "  # noqa: S608 - constant columns
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (project_id, attribute_key) DO UPDATE SET "
                f"{', '.join(f'{c} = EXCLUDED.{c}' for c in facts)}, "
                "updated_at = CURRENT_TIMESTAMP",
                (
                    self._project_id,
                    *row._replace(lineage_json=Jsonb(row.lineage_json)),  # type: ignore[arg-type]
                ),
            )

    def delete_inputs(self, keys: Collection[str] | None = None) -> None:
        with self._connections.connection() as conn:
            if keys is None:
                conn.execute(
                    "DELETE FROM grid_input WHERE project_id = %s", (self._project_id,)
                )
                return
            conn.execute(
                "DELETE FROM grid_input "
                "WHERE project_id = %s AND attribute_key = ANY(%s)",
                (self._project_id, list(keys)),
            )
