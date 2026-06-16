"""DuckDB-backed ``FeatureTypeRepository``."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature_type import FeatureTypeRow, GeometryFamily

_COLUMNS = (
    "id, type_slug, name, geometry_family, description, parent_type_slug, metadata_json"
)


def _row_from_tuple(row: tuple[Any, ...]) -> FeatureTypeRow:
    return FeatureTypeRow(
        id=FeatureTypeId(row[0]),
        type_slug=row[1],
        name=row[2],
        geometry_family=row[3],
        description=row[4],
        parent_type_slug=row[5],
        metadata_json=json.loads(row[6]) if isinstance(row[6], str) else row[6],
    )


class DuckdbFeatureTypeRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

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
        existing = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.feature_type WHERE type_slug = ?",
            [type_slug],
        ).fetchone()
        if existing is not None:
            self._con.execute(
                "UPDATE curated.feature_type SET name = ?, geometry_family = ?, "
                "description = ?, parent_type_slug = ?, metadata_json = ? "
                "WHERE type_slug = ?",
                [
                    name,
                    geometry_family,
                    description,
                    parent_type_slug,
                    json.dumps(metadata_json or {}),
                    type_slug,
                ],
            )
            row = self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.feature_type WHERE type_slug = ?",
                [type_slug],
            ).fetchone()
            assert row is not None
            return _row_from_tuple(row)

        new_id = uuid4()
        self._con.execute(
            f"INSERT INTO curated.feature_type ({_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                str(new_id),
                type_slug,
                name,
                geometry_family,
                description,
                parent_type_slug,
                json.dumps(metadata_json or {}),
            ],
        )
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.feature_type WHERE id = ?",
            [str(new_id)],
        ).fetchone()
        assert row is not None
        return _row_from_tuple(row)

    def get_by_slug(self, type_slug: str) -> FeatureTypeRow:
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.feature_type WHERE type_slug = ?",
            [type_slug],
        ).fetchone()
        if row is None:
            raise NotFoundError(type_slug)
        return _row_from_tuple(row)

    def list(self) -> list[FeatureTypeRow]:
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.feature_type ORDER BY type_slug"
        ).fetchall()
        return [_row_from_tuple(r) for r in rows]


__all__ = ["DuckdbFeatureTypeRepository"]
