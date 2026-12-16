"""DuckDB ``GridRecords``: ``curated.grid`` and ``curated.grid_input`` (ADR 0028)."""

from __future__ import annotations

import json
from collections.abc import Collection

import duckdb

from ghsci.spatial.lattice import Lattice
from ghsci.storage.duckdb._shared import coerce_json
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.grid_layers import GridInputRow, GridRow


class DuckdbGridRecords:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def grid(self) -> GridRow | None:
        row = self._con.execute(
            "SELECT crs, transform_json, grid_digest FROM curated.grid"
        ).fetchone()
        if row is None:
            return None
        a, b, c, d, e, f = (float(v) for v in coerce_json(row[1]))
        return GridRow(Lattice(row[0], (a, b, c, d, e, f)), row[2])

    def put_grid(self, row: GridRow | None) -> None:
        with atomic(self._con):
            self._con.execute("DELETE FROM curated.grid")
            if row is not None:
                self._con.execute(
                    "INSERT INTO curated.grid VALUES (?, ?, ?)",
                    [
                        row.lattice.crs,
                        json.dumps(row.lattice.transform),
                        row.grid_digest,
                    ],
                )

    def inputs(self) -> list[GridInputRow]:
        rows = self._con.execute(
            f"SELECT {', '.join(GridInputRow._fields)} FROM curated.grid_input"  # noqa: S608 - constant columns
        ).fetchall()
        found = [GridInputRow(*row) for row in rows]
        return [r._replace(lineage_json=coerce_json(r.lineage_json)) for r in found]

    def result_digests(self) -> set[str]:
        rows = self._con.execute(
            "SELECT DISTINCT grid_layer_digest FROM curated.indicator_result_set "
            "WHERE grid_layer_digest IS NOT NULL"
        ).fetchall()
        return {digest for (digest,) in rows}

    def put_input(self, row: GridInputRow) -> None:
        self._con.execute(
            "INSERT OR REPLACE INTO curated.grid_input "  # noqa: S608 - constant columns
            f"({', '.join(GridInputRow._fields)}, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
            list(row._replace(lineage_json=json.dumps(row.lineage_json))),  # type: ignore[arg-type]
        )

    def delete_inputs(self, keys: Collection[str] | None = None) -> None:
        if keys is None:
            self._con.execute("DELETE FROM curated.grid_input")
        else:
            self._con.execute(
                "DELETE FROM curated.grid_input "
                "WHERE list_contains(?::VARCHAR[], attribute_key)",
                [list(keys)],
            )
