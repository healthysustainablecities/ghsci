"""Postgres ``FeatureTypeRepository``."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureTypeId, ProjectId, new_row_id
from ghsci.storage.interfaces.feature_type import FeatureTypeRow, GeometryFamily
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, type_slug, name, geometry_family, description, parent_type_slug, metadata_json"
)


def _row(d: dict[str, Any]) -> FeatureTypeRow:
    return FeatureTypeRow(
        id=FeatureTypeId(d["id"]),
        type_slug=d["type_slug"],
        name=d["name"],
        geometry_family=d["geometry_family"],
        description=d["description"],
        parent_type_slug=d["parent_type_slug"],
        metadata_json=json_or(d["metadata_json"], {}),
    )


class PostgresFeatureTypeRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def upsert_feature_type(
        self,
        *,
        type_slug: str,
        name: str,
        geometry_family: GeometryFamily,
        description: str | None = None,
        parent_type_slug: str | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> FeatureTypeRow:
        # ONE statement. The baseline does SELECT, then UPDATE-and-re-SELECT or
        # INSERT-and-re-SELECT — three round trips and a race between the first
        # two, which is only invisible because DuckDB admits one writer.
        # ux_feature_type_project_slug is what makes the conflict target valid.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "INSERT INTO feature_type (id, project_id, type_slug, name, "
                "geometry_family, description, parent_type_slug, metadata_json) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (project_id, type_slug) DO UPDATE SET "
                "name = EXCLUDED.name, "
                "geometry_family = EXCLUDED.geometry_family, "
                "description = EXCLUDED.description, "
                "parent_type_slug = EXCLUDED.parent_type_slug, "
                "metadata_json = EXCLUDED.metadata_json "
                f"RETURNING {_COLUMNS}",
                (
                    new_row_id(),
                    self._project_id,
                    type_slug,
                    name,
                    geometry_family,
                    description,
                    parent_type_slug,
                    Jsonb(metadata_json or {}),
                ),
            )
            row = cur.fetchone()
        assert row is not None, "upsert always returns a row"
        return _row(row)

    def get_by_slug(self, type_slug: str) -> FeatureTypeRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM feature_type "
                "WHERE project_id = %s AND type_slug = %s",
                (self._project_id, type_slug),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(type_slug)
        return _row(row)

    def list(self) -> list[FeatureTypeRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM feature_type "
                "WHERE project_id = %s ORDER BY type_slug",
                (self._project_id,),
            )
            return [_row(r) for r in cur.fetchall()]


__all__ = ["PostgresFeatureTypeRepository"]
