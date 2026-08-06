"""Indicator result materialization contracts.

The canonical indicator output remains ``curated.indicator_result``. This module
only defines the deterministic projection identity used by lazy file outputs
such as GeoParquet and PMTiles, so future materializers can register
``catalog.file_asset`` rows without inventing per-call path or metadata shapes.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ghsci.storage.ids import IndicatorResultSetId, ProjectId, ScenarioId

IndicatorMaterializationKind = Literal["geoparquet", "pmtiles"]

_FORMAT_BY_KIND: dict[IndicatorMaterializationKind, str] = {
    "geoparquet": "geoparquet",
    "pmtiles": "pmtiles",
}


class IndicatorMaterializationKey(BaseModel):
    """Stable identity for a lazy projection of one indicator result set."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: ProjectId
    result_set_id: IndicatorResultSetId
    indicator_slug: str
    kind: IndicatorMaterializationKind
    network_mode: str | None = None
    scenario_id: ScenarioId | None = None
    crs: str = "EPSG:4326"

    @field_validator("indicator_slug")
    @classmethod
    def _slug_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("indicator_slug must be non-empty")
        return value

    def storage_uri(self) -> str:
        """Result-set-keyed serving URI, independent of display names or params."""

        suffix = "parquet" if self.kind == "geoparquet" else "pmtiles"
        return (
            f"projects/{self.project_id}/serving/indicators/"
            f"{self.result_set_id}/{self.kind}/result.{suffix}"
        )

    def file_asset_format(self) -> str:
        return _FORMAT_BY_KIND[self.kind]

    def file_asset_metadata(self) -> dict[str, Any]:
        """Metadata shape to pass to ``FileAssetRepository.register_file_asset``."""

        return {
            "role": "materialization",
            "source_table": "curated.indicator_result",
            "source_indicator_result_set_id": str(self.result_set_id),
            "indicator_slug": self.indicator_slug,
            "materialization_kind": self.kind,
            "network_mode": self.network_mode,
            "scenario_id": str(self.scenario_id) if self.scenario_id else None,
            "crs": self.crs,
            "canonical_rows_authoritative": True,
        }


__all__ = ["IndicatorMaterializationKey", "IndicatorMaterializationKind"]
