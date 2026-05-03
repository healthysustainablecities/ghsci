"""``DatasetPresetRepository`` — read-only over ``catalog.dataset_preset``.

The Layer A reference table of bundled dataset presets users select via
``SourceSelection.preset``. Per
``docs/architecture/06_CANONICAL_DATA_MODEL.md`` `catalog.dataset_preset`
this is **app-catalog data**: ships with each release, read-only at
runtime, seeds ``catalog.data_source`` rows when first chosen.

In v1 the source of truth lives in code (``ghsci.catalog.PresetRegistry``);
M3 lands the per-project DB projection. This Protocol abstracts away
that storage choice so callers depend on the port, not the registry
location.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict


class DatasetPresetRow(BaseModel):
    """One row from ``catalog.dataset_preset``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    loader: str
    default_params_json: dict[str, Any] = {}
    metadata_json: dict[str, Any] = {}
    display_order: int = 0
    available_from: date | None = None
    available_to: date | None = None


class DatasetPresetRepository(Protocol):
    """Read-only access to the bundled dataset-preset catalog."""

    def get(self, preset_id: str) -> DatasetPresetRow:
        """Fetch one row. Raises ``NotFoundError`` for unknown ids."""

    def list(self, *, loader: str | None = None) -> list[DatasetPresetRow]:
        """All available presets, optionally filtered by loader slug."""
