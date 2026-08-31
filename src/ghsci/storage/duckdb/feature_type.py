"""DuckDB-backed ``FeatureTypeRepository``."""

from __future__ import annotations

import json
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import (
    fetch_all_dicts,
    fetch_one_dict,
    json_field,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.feature_type import FeatureTypeRow, GeometryFamily
from ghsci.storage.row_mapping import feature_type_row

_COLUMNS = (
    "id, type_slug, name, geometry_family, description, parent_type_slug, metadata_json"
)


def _row_from_dict(d: dict[str, Any]) -> FeatureTypeRow:
    return feature_type_row(d, json_of=json_field)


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
        existing = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.feature_type WHERE type_slug = ?",
                [type_slug],
            )
        )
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
            row = fetch_one_dict(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM curated.feature_type WHERE type_slug = ?",
                    [type_slug],
                )
            )
            assert row is not None
            return _row_from_dict(row)

        new_id = new_row_id()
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
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.feature_type WHERE id = ?",
                [str(new_id)],
            )
        )
        assert row is not None
        return _row_from_dict(row)

    def get_by_slug(self, type_slug: str) -> FeatureTypeRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.feature_type WHERE type_slug = ?",
                [type_slug],
            )
        )
        if row is None:
            raise NotFoundError(type_slug)
        return _row_from_dict(row)

    def list(self) -> list[FeatureTypeRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.feature_type ORDER BY type_slug"
            )
        )
        return [_row_from_dict(r) for r in rows]


__all__ = ["DuckdbFeatureTypeRepository"]
