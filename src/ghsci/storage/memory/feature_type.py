"""In-memory ``FeatureTypeRepository``."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature_type import FeatureTypeRow, GeometryFamily


class InMemoryFeatureTypeRepository:
    def __init__(self) -> None:
        self._rows: dict[FeatureTypeId, FeatureTypeRow] = {}
        self._by_slug: dict[str, FeatureTypeId] = {}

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
        existing_id = self._by_slug.get(type_slug)
        if existing_id is not None:
            existing = self._rows[existing_id]
            updated = existing.model_copy(
                update={
                    "name": name,
                    "geometry_family": geometry_family,
                    "description": description,
                    "parent_type_slug": parent_type_slug,
                    "metadata_json": dict(metadata_json or {}),
                }
            )
            self._rows[existing_id] = updated
            return updated

        row = FeatureTypeRow(
            id=FeatureTypeId(uuid4()),
            type_slug=type_slug,
            name=name,
            geometry_family=geometry_family,
            description=description,
            parent_type_slug=parent_type_slug,
            metadata_json=dict(metadata_json or {}),
        )
        self._rows[row.id] = row
        self._by_slug[type_slug] = row.id
        return row

    def get_by_slug(self, type_slug: str) -> FeatureTypeRow:
        try:
            return self._rows[self._by_slug[type_slug]]
        except KeyError as exc:
            raise NotFoundError(type_slug) from exc

    def list(self) -> list[FeatureTypeRow]:
        return sorted(self._rows.values(), key=lambda r: r.type_slug)


__all__ = ["InMemoryFeatureTypeRepository"]
