"""``curated.feature_type`` registry."""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import FeatureTypeId

GeometryFamily = Literal["point", "linestring", "polygon", "multi", "raster", "graph"]


class FeatureTypeRow(BaseModel):
    """One row from ``curated.feature_type``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FeatureTypeId
    type_slug: str
    name: str
    geometry_family: GeometryFamily
    description: str | None = None
    parent_type_slug: str | None = None
    metadata_json: dict[str, Any] = {}


class FeatureTypeRepository(Protocol):
    """Idempotent feature_type registry."""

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
        """Idempotent on ``type_slug``."""

    def get_by_slug(self, type_slug: str) -> FeatureTypeRow:
        """Single-row fetch. Raises ``NotFoundError``."""

    def list(self) -> list[FeatureTypeRow]:
        """All registered types, ordered by slug."""


__all__ = ["FeatureTypeRepository", "FeatureTypeRow", "GeometryFamily"]
